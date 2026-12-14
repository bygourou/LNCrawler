import logging
import secrets
from typing import Any, cast

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from rest_framework import generics, permissions, status
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from api_project.schema import extend_schema
from auth_app.models import CustomUser, PasswordResetToken
from auth_app.serializers import (
    AuthTokenSerializer,
    AuthTokenUserSerializer,
    ChangePasswordSerializer,
    ForgotPasswordSerializer,
    LoginSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    UserExistsQuerySerializer,
    UserExistsSerializer,
)
from lncrawler_api.serializers.users_serializers import UserSerializer

logger = logging.getLogger(__name__)
User = get_user_model()


class LoginRateThrottle(AnonRateThrottle):
    scope = "login"


class RegisterRateThrottle(AnonRateThrottle):
    scope = "register"


class PasswordResetRateThrottle(AnonRateThrottle):
    scope = "password_reset"


class UserExistsRateThrottle(AnonRateThrottle):
    scope = "user_exists"


def send_password_reset_email(user: CustomUser, reset_token: str) -> bool:
    reset_url = f"{settings.SITE_URL}/reset-password?token={reset_token}"
    subject = "Password Reset Request - LN Crawler"

    text_content = f"""
    Password Reset Request

    Hello {user.username},

    You have requested to reset your password. Copy and paste this URL into your browser to reset your password:

    {reset_url}

    This link will expire in 24 hours.

    If you didn't request this password reset, please ignore this email.

    Best regards,
    LN Crawler Team
    """

    html_content = f"""
    <html>
    <body>
        <h2>Password Reset Request</h2>
        <p>Hello {user.username},</p>
        <p>You have requested to reset your password. Click the link below to reset your password:</p>
        <p><a href="{reset_url}" style="background-color: #4CAF50; color: white; padding: 14px 25px; text-decoration: none; border-radius: 4px;">Reset Password</a></p>
        <p>If the button doesn't work, copy and paste this URL into your browser:</p>
        <p>{reset_url}</p>
        <p>This link will expire in 24 hours.</p>
        <p>If you didn't request this password reset, please ignore this email.</p>
        <br>
        <p>Best regards,<br>LN Crawler Team</p>
    </body>
    </html>
    """

    message = EmailMultiAlternatives(
        subject,
        text_content,
        f"{settings.EMAIL_SENDER_NAME} <{settings.DEFAULT_FROM_EMAIL}>",
        [user.email],
    )
    message.attach_alternative(html_content, "text/html")
    return message.send() > 0


@extend_schema(responses={201: AuthTokenUserSerializer})
class RegisterView(generics.CreateAPIView[CustomUser]):
    queryset = User.objects.all()  # ty: ignore[invalid-assignment] -- AUTH_USER_MODEL resolves to CustomUser under django-stubs (mypy); ty sees AbstractBaseUser
    serializer_class = RegisterSerializer
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (RegisterRateThrottle,)

    @extend_schema(request=RegisterSerializer)
    def create(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        token, _created = Token.objects.get_or_create(user=user)
        return Response(
            AuthTokenUserSerializer(
                {"token": token.key, "user": user},
                context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (LoginRateThrottle,)

    @extend_schema(request=LoginSerializer, responses={200: AuthTokenUserSerializer})
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"]
        password = serializer.validated_data["password"]
        user = authenticate(username=username, password=password)

        if user:
            # Token-only API: no Django session is established, which avoids
            # login CSRF / session fixation.
            token, _created = Token.objects.get_or_create(user=user)
            return Response(
                AuthTokenUserSerializer({"token": token.key, "user": user}).data,
                status=status.HTTP_200_OK,
            )

        raise AuthenticationFailed("Invalid Credentials")


class LogoutView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(request=None, responses={204: None})
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        auth_token = getattr(request.user, "auth_token", None)
        if auth_token is not None:
            auth_token.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)


class UserProfileView(generics.RetrieveUpdateAPIView[CustomUser]):
    permission_classes = (IsAuthenticated,)
    serializer_class = UserSerializer

    def get_object(self) -> CustomUser:
        return cast(CustomUser, self.request.user)


class UserExistsView(APIView):
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (UserExistsRateThrottle,)

    @extend_schema(
        parameters=[UserExistsQuerySerializer], responses={200: UserExistsSerializer}
    )
    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = UserExistsQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"]
        email = serializer.validated_data["email"]

        username_exists = (
            User.objects.filter(username=username).exists() if username else False
        )
        email_exists = User.objects.filter(email=email).exists() if email else False

        return Response(
            UserExistsSerializer(
                {
                    "username_exists": username_exists,
                    "email_exists": email_exists,
                }
            ).data
        )


class ChangePasswordView(APIView):
    permission_classes = (IsAuthenticated,)

    @extend_schema(
        request=ChangePasswordSerializer, responses={200: AuthTokenSerializer}
    )
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = ChangePasswordSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        # Set new password
        cast(CustomUser, request.user).set_password(
            serializer.validated_data["new_password"]
        )
        cast(CustomUser, request.user).save()

        # Invalidate all existing tokens for security
        Token.objects.filter(user=cast(CustomUser, request.user)).delete()

        # Create new token
        new_token = Token.objects.create(user=cast(CustomUser, request.user))

        return Response(
            AuthTokenSerializer({"token": new_token.key}).data,
            status=status.HTTP_200_OK,
        )


class ForgotPasswordView(APIView):
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (PasswordResetRateThrottle,)

    @extend_schema(request=ForgotPasswordSerializer, responses={204: None})
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        user = User.objects.filter(email=email).first()

        if user:
            # Only one outstanding reset token per account: retire the
            # previous ones so an older (possibly leaked) link cannot be used.
            PasswordResetToken.objects.filter(user=user, used=False).update(used=True)
            raw_token = secrets.token_urlsafe(32)
            PasswordResetToken.objects.create(
                user=user, token=PasswordResetToken.hash_token(raw_token)
            )
            try:
                send_password_reset_email(user, raw_token)  # ty: ignore[invalid-argument-type] -- user is a CustomUser under django-stubs (mypy); ty sees AbstractBaseUser
            except Exception as e:  # noqa: BLE001 -- best-effort email; the endpoint must always answer generically
                logger.error(f"Error sending password reset email: {e}")

        # Always return the same response so the endpoint cannot be used to
        # discover which emails are registered.
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResetPasswordView(APIView):
    permission_classes = (permissions.AllowAny,)
    throttle_classes = (PasswordResetRateThrottle,)

    @extend_schema(request=ResetPasswordSerializer, responses={204: None})
    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        token = serializer.validated_data["token"]
        new_password = serializer.validated_data["new_password"]

        with transaction.atomic():
            reset_token = (
                PasswordResetToken.objects.select_for_update()
                .filter(token=PasswordResetToken.hash_token(token))
                .first()
            )

            if reset_token is None or not reset_token.is_valid():
                raise ValidationError("Invalid or expired reset token.")

            user = reset_token.user
            user.set_password(new_password)
            user.save()

            # Burn every outstanding reset token for this account.
            PasswordResetToken.objects.filter(user=user).update(used=True)

            # Invalidate all existing auth tokens for security
            Token.objects.filter(user=user).delete()

            return Response(status=status.HTTP_204_NO_CONTENT)
