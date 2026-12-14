from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from auth_app.models import CustomUser, PasswordResetToken
from lncrawler_api.serializers.users_serializers import UserSerializer

User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer[CustomUser]):
    password = serializers.CharField(write_only=True, required=True)
    password2 = serializers.CharField(write_only=True, required=True)

    class Meta:  # ty: ignore[incompatible-attribute-override] -- ty mishandles generic ModelSerializer Meta; mypy (the reference checker) accepts it
        model = User
        fields = ("username", "password", "password2", "email", "profile_pic")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # Give the similarity validator a user-like object so it can compare
        # the password against the chosen username/email.
        user = User(username=attrs.get("username", ""), email=attrs.get("email", ""))
        validate_password(attrs["password"], user=user)
        if attrs["password"] != attrs["password2"]:
            raise serializers.ValidationError(
                {"password": "Password fields didn't match."}
            )
        return attrs

    def create(self, validated_data: dict[str, Any]) -> CustomUser:
        validated_data.pop("password2")
        user = User.objects.create_user(**validated_data)  # ty: ignore[missing-attribute] -- AUTH_USER_MODEL manager has create_user; ty resolves the user model as AbstractBaseUser
        return user


class UserExistsQuerySerializer(serializers.Serializer[Any]):
    username = serializers.CharField(required=False, allow_blank=True, default="")
    email = serializers.EmailField(required=False, allow_blank=True, default="")


class UserExistsSerializer(serializers.Serializer[Any]):
    username_exists = serializers.BooleanField(read_only=True)
    email_exists = serializers.BooleanField(read_only=True)


class AuthTokenSerializer(serializers.Serializer[Any]):
    token = serializers.CharField(read_only=True)


class AuthTokenUserSerializer(serializers.Serializer[Any]):
    token = serializers.CharField(read_only=True)
    user = serializers.SerializerMethodField()

    @extend_schema_field(UserSerializer)
    def get_user(self, obj: dict[str, Any]) -> ReturnDict[str, Any]:
        return UserSerializer(obj["user"], context=self.context).data


class LoginSerializer(serializers.Serializer[Any]):
    username = serializers.CharField(required=True)
    password = serializers.CharField(required=True, write_only=True)


class ChangePasswordSerializer(serializers.Serializer[Any]):
    old_password = serializers.CharField(required=True, write_only=True)
    new_password = serializers.CharField(required=True, write_only=True)
    new_password2 = serializers.CharField(required=True, write_only=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # Pass the requesting user so the similarity validator can compare
        # against username/email.
        validate_password(attrs["new_password"], user=self.context["request"].user)
        if attrs["new_password"] != attrs["new_password2"]:
            raise serializers.ValidationError(
                {"new_password": "New password fields didn't match."}
            )
        return attrs

    def validate_old_password(self, value: str) -> str:
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Old password is incorrect.")
        return value


class ForgotPasswordSerializer(serializers.Serializer[Any]):
    email = serializers.EmailField(required=True)


class ResetPasswordSerializer(serializers.Serializer[Any]):
    token = serializers.CharField(required=True)
    new_password = serializers.CharField(required=True, write_only=True)
    new_password2 = serializers.CharField(required=True, write_only=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # Resolve the token's user so the similarity validator has context.
        reset_token = PasswordResetToken.objects.filter(
            token=PasswordResetToken.hash_token(attrs["token"])
        ).first()
        validate_password(
            attrs["new_password"],
            user=reset_token.user if reset_token else None,
        )
        if attrs["new_password"] != attrs["new_password2"]:
            raise serializers.ValidationError(
                {"new_password": "Password fields didn't match."}
            )
        return attrs
