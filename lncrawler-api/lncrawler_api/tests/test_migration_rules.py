"""Rules for the migration files of crawler v3, enforced on every run.

Every migration written after ``0125_weekly_source_view_is_bot`` (the last one before v3)
must be safe to apply while the site serves traffic: no rewrite of an existing column, no
not-null flip without a validated check, no data change hidden in a migration, no index
built in the foreground, no foreign key validated in one go, and one DDL statement per
migration so a failed run leaves a state a human can reason about.

Exceptions are declared in ``ALLOWED`` with the reason, never silently.
"""

import re
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase, TransactionTestCase

APP = "lncrawler_api"

# The last migration before the v3 work started; everything after it is checked.
LAST_V2_MIGRATION = "0125_weekly_source_view_is_bot"

# (migration, rule) -> why it is allowed. Keep the reasons short and factual.
ALLOWED = {
    # Pre-release squash (owner, 2026-12-11): prod had applied none of the originals
    # (0136-0171 one nullable column/table each; 0174-0184 small-table removals and the
    # genre rewrite), so the statements were concatenated verbatim into one migration
    # per group instead of ~49 files. The statement-level rules above still check every
    # statement; only the count-per-file rule is waived, and the Chapter swap (0137) is
    # kept apart as the one risky window step.
    (
        "0136_v3_window_fields",
        "one DDL per migration",
    ): "squashed 0136-0171 before first prod apply",
    (
        "0137_v3_window_chapter_pos_swap",
        "one DDL per migration",
    ): "squashed 0172-0173 (constraint attach + old index drop)",
    (
        "0138_v3_window_removals_genres",
        "one DDL per migration",
    ): "squashed 0174-0184 before first prod apply",
    # Feature removal: the six audiobook tables are dropped together in 0140,
    # after the risky concurrent job-constraint rebuild in 0139.
    (
        "0140_remove_audiobooks",
        "one DDL per migration",
    ): "feature removal: six table drops, all metadata-fast",
}

# A constant default is a number, a quoted string, or a boolean/NULL literal. Django emits
# booleans in lowercase (`DEFAULT false`), so the literals match case-insensitively.
_CONSTANT_DEFAULT = re.compile(
    r"""^(?:
        -?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?
      | '(?:[^']|'')*'(?:::[a-zA-Z_ ]+(?:\(\d+(?:, ?\d+)?\))?(?:\[\])?)?
      | true|false|null
    )$""",
    re.VERBOSE | re.IGNORECASE,
)
_TABLE = re.compile(
    r'\b(?:TABLE|ON|FROM|UPDATE|INTO)\s+"?([a-zA-Z_][\w]*)"?', re.IGNORECASE
)
# The default's own expression only: it stops at the next column keyword (`DEFAULT 0 CHECK ...`).
_ADD_COLUMN_DEFAULT = re.compile(
    r'ADD COLUMN\s+"?\w+"?\s+[^;]*?\bDEFAULT\s+(.*?)'
    r"(?=\s+(?:NOT\s+NULL|NULL|CHECK|REFERENCES|UNIQUE|PRIMARY|CONSTRAINT)\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_RUN_PYTHON = "-- Raw Python operation"


def _migration_names():
    """Every migration of the app newer than the last v2 one, in name order."""
    number_of = lambda name: int(name.split("_", 1)[0])
    cutoff = number_of(LAST_V2_MIGRATION)
    names = [
        name
        for (app_label, name) in MigrationLoader(None).disk_migrations
        if app_label == APP and number_of(name) > cutoff
    ]
    return sorted(names)


def _sqlmigrate(name):
    out = StringIO()
    call_command("sqlmigrate", APP, name, stdout=out, stderr=StringIO())
    return out.getvalue()


# The sanctioned not-null sequence: add the check NOT VALID (it takes no long
# lock), validate it, then flip the column. Grouped: table, constraint, column.
_ADD_CHECK = re.compile(
    r'ALTER TABLE\s+"?(\w+)"?\s+ADD CONSTRAINT\s+"?(\w+)"?\s+'
    r'CHECK\s*\(\s*"?(\w+)"?\s+IS NOT NULL\s*\)\s+NOT VALID',
    re.IGNORECASE,
)
_VALIDATE_CHECK = re.compile(
    r'ALTER TABLE\s+"?(\w+)"?\s+VALIDATE CONSTRAINT\s+"?(\w+)"?', re.IGNORECASE
)
_ADD_COLUMN = re.compile(
    r'ALTER TABLE\s+"?(\w+)"?\s+ADD COLUMN\s+"?(\w+)"?', re.IGNORECASE
)
_DROP_DEFAULT = re.compile(
    r'ALTER TABLE\s+"?(\w+)"?\s+ALTER COLUMN\s+"?(\w+)"?\s+DROP DEFAULT', re.IGNORECASE
)


def _statements(sql):
    """The SQL statements of a migration, without the comment blocks sqlmigrate prints."""
    body = "\n".join(
        line for line in sql.splitlines() if not line.strip().startswith("--")
    )
    return [statement.strip() for statement in body.split(";") if statement.strip()]


def _not_null_check(statements, table, column):
    """The constraint making ``column`` of ``table`` not null: added NOT VALID here, then validated.

    Both statements must name the same table: a check on one table says nothing about another.
    """
    for index, statement in enumerate(statements):
        added = _ADD_CHECK.search(statement)
        if not added:
            continue
        added_table, constraint, added_column = (
            part.lower() for part in added.groups()
        )
        if (added_table, added_column) != (table.lower(), column.lower()):
            continue
        validated = any(
            match
            and match.group(1).lower() == added_table
            and match.group(2).lower() == constraint
            for match in (_VALIDATE_CHECK.search(other) for other in statements)
        )
        if validated:
            return constraint
    return None


class MigrationRulesTests(SimpleTestCase):
    # sqlmigrate needs the connection; nothing here writes.
    databases = {"default"}

    def _check(self, name, sql) -> None:
        problems = []
        statements = _statements(sql)

        def flag(rule, detail) -> None:
            if (name, rule) in ALLOWED:
                return
            problems.append(f"{name}: {rule}: {detail}")

        if _RUN_PYTHON in sql:
            flag(
                "RunPython",
                "data changes belong in a management command, not a migration",
            )

        created_tables = {
            match.group(1)
            for statement in statements
            if re.match(r"CREATE TABLE", statement, re.IGNORECASE)
            for match in _TABLE.finditer(statement)
        }

        def on_existing(statement, *keywords):
            """The statement touches a table that exists before this migration."""
            words = " ".join(keywords)
            if not re.match(rf"\s*{words}", statement, re.IGNORECASE):
                return False
            match = _TABLE.search(statement)
            return match is not None and match.group(1) not in created_tables

        def add_column_shape(statement):
            """The column whose 'add a not-null column with a default' shape the statement belongs to.

            Django always follows ``ADD COLUMN ... DEFAULT x NOT NULL`` with ``ALTER COLUMN ...
            DROP DEFAULT``: the default only fills the rows already there, and the column keeps
            none (which is why every raw INSERT must name such a column itself). The
            two statements are one shape — a constant default is allowed, and a NOT NULL column
            cannot be added without one. Every other rule still applies to the ADD COLUMN.
            """
            added = _ADD_COLUMN.match(statement)
            if added:
                return (added.group(1).lower(), added.group(2).lower())
            dropped = _DROP_DEFAULT.match(statement)
            if dropped and any(
                match
                and match.group(1).lower() == dropped.group(1).lower()
                and match.group(2).lower() == dropped.group(2).lower()
                for match in (_ADD_COLUMN.match(other) for other in statements)
            ):
                return (dropped.group(1).lower(), dropped.group(2).lower())
            return None

        def not_null_shape(statement):
            """The constraint whose 'make a column not null' shape the statement belongs to.

            The sanctioned way is three statements (`ADD CONSTRAINT ... NOT VALID`,
            `VALIDATE CONSTRAINT`, `ALTER COLUMN ... SET NOT NULL`); they are one DDL shape,
            keyed by the constraint so two of them are still two shapes.
            """
            added = _ADD_CHECK.search(statement)
            if added:
                return added.group(2).lower()
            validate = _VALIDATE_CHECK.search(statement)
            if validate and any(
                added
                and added.group(1).lower() == validate.group(1).lower()
                and added.group(2).lower() == validate.group(2).lower()
                for added in (_ADD_CHECK.search(other) for other in statements)
            ):
                return validate.group(2).lower()
            set_null = re.search(
                r'ALTER TABLE\s+"?(\w+)"?\s+ALTER COLUMN\s+"?(\w+)"?\s+SET NOT NULL',
                statement,
                re.IGNORECASE,
            )
            if set_null:
                return _not_null_check(statements, set_null.group(1), set_null.group(2))
            return None

        ddl = []
        for index, statement in enumerate(statements):
            if re.match(r"SET\s+CONSTRAINTS\b", statement, re.IGNORECASE):
                # Django follows `ADD COLUMN ... REFERENCES` with this; it is part of the
                # statement above, not a session setting the migration chose.
                continue
            if re.match(r"SET\s+", statement, re.IGNORECASE):
                if not re.match(r"SET lock_timeout = '5s'$", statement):
                    flag("SET", f"unexpected session setting: {statement}")
                continue
            for label, keywords in (
                ("UPDATE", ("UPDATE",)),
                ("DELETE", ("DELETE",)),
                ("ALTER TABLE", ("ALTER", "TABLE")),
                ("CREATE INDEX", ("CREATE",)),
                ("COMMENT", ("COMMENT",)),
                ("DROP", ("DROP",)),
            ):
                if on_existing(statement, *keywords):
                    ddl.append((label, statement, index))
                    break

        for label, statement, index in ddl:
            if label in ("UPDATE", "DELETE"):
                flag(
                    label,
                    f"{label} on a table that exists before the window: {statement}",
                )
            if label == "ALTER TABLE":
                if re.search(
                    r"ALTER COLUMN\s+\S+\s+(?:SET DATA )?TYPE", statement, re.IGNORECASE
                ):
                    flag("ALTER COLUMN TYPE", statement)
                if re.search(
                    r"ALTER COLUMN\s+\S+\s+SET NOT NULL", statement, re.IGNORECASE
                ):
                    # Allowed only after this migration added a NOT VALID check on that very
                    # column of that very table and validated it.
                    if not not_null_shape(statement):
                        flag("SET NOT NULL", statement)
                default = _ADD_COLUMN_DEFAULT.search(statement)
                if default and not _CONSTANT_DEFAULT.match(default.group(1).strip()):
                    flag("ADD COLUMN default", statement)
                # Django writes a foreign key as `ADD COLUMN ... REFERENCES ...` (which
                # validates the existing rows) and only `ADD CONSTRAINT ... NOT VALID` when
                # the migration is hand-written through SeparateDatabaseAndState.
                if re.search(r"ADD COLUMN.*REFERENCES", statement, re.IGNORECASE):
                    flag(
                        "FOREIGN KEY",
                        f"adding a foreign key column validates the table: {statement}",
                    )
                if re.search(
                    r"ADD CONSTRAINT.*REFERENCES", statement, re.IGNORECASE
                ) and not re.search(r"NOT VALID", statement, re.IGNORECASE):
                    flag("FOREIGN KEY", f"foreign key validated in one go: {statement}")
            if label == "CREATE INDEX" and "CONCURRENTLY" not in statement.upper():
                flag("CREATE INDEX", f"index built in the foreground: {statement}")

        shapes = {
            ("not null", not_null_shape(statement))
            if not_null_shape(statement)
            else ("add column", add_column_shape(statement))
            if add_column_shape(statement)
            else ("ddl", index)
            for _label, statement, index in ddl
        }
        if len(shapes) > 1:
            flag(
                "one DDL per migration",
                "; ".join(statement for _label, statement, _index in ddl),
            )
        if ddl and "SET lock_timeout = '5s'" not in sql:
            flag(
                "lock_timeout", "a migration that alters an existing table must set it"
            )
        for problem in problems:
            self.fail(problem)

    def test_new_migrations_follow_the_rules(self) -> None:
        names = _migration_names()
        self.assertTrue(names, "no migration newer than the last v2 one is checked")
        for name in names:
            with self.subTest(migration=name):
                self._check(name, _sqlmigrate(name))

    def _problems(self, sql, lock_timeout=True):
        """The rule violations of a synthetic migration (``SET lock_timeout`` is added)."""
        if lock_timeout:
            sql = "SET lock_timeout = '5s';\n" + sql
        try:
            self._check("9999_synthetic", sql)
        except AssertionError as failure:
            return str(failure)
        return ""

    def test_a_constant_default_passes_and_a_function_one_does_not(self) -> None:
        self.assertEqual(
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "a" integer DEFAULT 0 NOT NULL;'
            ),
            "",
        )
        self.assertEqual(
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "b" boolean DEFAULT false NOT NULL;'
            ),
            "",
        )
        self.assertIn(
            "ADD COLUMN default",
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "c" timestamp DEFAULT now() NULL;'
            ),
        )

    def test_a_column_type_change_is_refused(self) -> None:
        self.assertIn(
            "ALTER COLUMN TYPE",
            self._problems('ALTER TABLE "t" ALTER COLUMN "c" TYPE bigint;'),
        )

    def test_a_not_null_flip_is_refused_without_its_not_valid_check(self) -> None:
        self.assertIn(
            "SET NOT NULL",
            self._problems('ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'),
        )
        # The sanctioned sequence is allowed and counts as one shape.
        self.assertEqual(
            self._problems(
                'ALTER TABLE "t" ADD CONSTRAINT "t_c_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "t_c_nn";\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
            "",
        )
        # ... but only when the validated check is on that very column, of that very table,
        # and was itself added NOT VALID (an ADD CONSTRAINT ... CHECK without it scans the
        # table under an exclusive lock, the hazard the rule exists for).
        broken = {
            "another column": (
                'ALTER TABLE "t" ADD CONSTRAINT "t_d_nn" CHECK ("d" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "t_d_nn";\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
            "another table": (
                'ALTER TABLE "z" ADD CONSTRAINT "t_c_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "z" VALIDATE CONSTRAINT "t_c_nn";\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
            "validated elsewhere": (
                'ALTER TABLE "z" ADD CONSTRAINT "t_c_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "t_c_nn";\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
            "added without NOT VALID": (
                'ALTER TABLE "t" ADD CONSTRAINT "t_c_nn" CHECK ("c" IS NOT NULL);\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "t_c_nn";\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
            "never validated": (
                'ALTER TABLE "t" ADD CONSTRAINT "t_c_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" ALTER COLUMN "c" SET NOT NULL;'
            ),
        }
        for reason, sql in broken.items():
            with self.subTest(reason=reason):
                self.assertIn("SET NOT NULL", self._problems(sql))

    def test_a_foreign_key_shape_is_refused(self) -> None:
        self.assertIn(
            "FOREIGN KEY",
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "user_id" bigint NULL '
                'CONSTRAINT "t_user_fk" REFERENCES "u" ("id");'
            ),
        )
        self.assertIn(
            "FOREIGN KEY",
            self._problems(
                'ALTER TABLE "t" ADD CONSTRAINT "t_user_fk" FOREIGN KEY ("user_id") REFERENCES "u" ("id");'
            ),
        )
        # A hand-written migration can add it NOT VALID (SeparateDatabaseAndState).
        self.assertNotIn(
            "FOREIGN KEY",
            self._problems(
                'ALTER TABLE "t" ADD CONSTRAINT "t_user_fk" FOREIGN KEY ("user_id") '
                'REFERENCES "u" ("id") NOT VALID;'
            ),
        )

    def test_an_index_is_built_concurrently(self) -> None:
        self.assertIn(
            "CREATE INDEX", self._problems('CREATE INDEX "t_a_idx" ON "t" ("a");')
        )
        self.assertEqual(
            self._problems('CREATE INDEX CONCURRENTLY "t_a_idx" ON "t" ("a");'), ""
        )

    def test_run_python_and_data_changes_are_refused(self) -> None:
        self.assertIn(
            "RunPython",
            self._problems(
                "BEGIN;\n-- Raw Python operation\n-- THIS OPERATION CANNOT BE WRITTEN AS SQL\nCOMMIT;"
            ),
        )
        self.assertIn("UPDATE", self._problems('UPDATE "t" SET "a" = 1;'))
        self.assertIn("DELETE", self._problems('DELETE FROM "t" WHERE "a" = 1;'))

    def test_two_checks_on_one_column_are_two_shapes(self) -> None:
        self.assertIn(
            "one DDL per migration",
            self._problems(
                'ALTER TABLE "t" ADD CONSTRAINT "a_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "a_nn";\n'
                'ALTER TABLE "t" ADD CONSTRAINT "b_nn" CHECK ("c" IS NOT NULL) NOT VALID;\n'
                'ALTER TABLE "t" VALIDATE CONSTRAINT "b_nn";'
            ),
        )

    def test_a_not_null_column_with_a_default_is_one_shape(self) -> None:
        # Django always drops the temporary default right after the ADD COLUMN (the default only
        # fills the existing rows); the pair is one shape, and the ADD COLUMN is still checked.
        self.assertEqual(
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "a" integer DEFAULT 0 NOT NULL;\n'
                'ALTER TABLE "t" ALTER COLUMN "a" DROP DEFAULT;'
            ),
            "",
        )
        # A DROP DEFAULT that no ADD COLUMN in this migration introduced is a shape of its own.
        self.assertIn(
            "one DDL per migration",
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "a" integer DEFAULT 0 NOT NULL;\n'
                'ALTER TABLE "t" ALTER COLUMN "a" DROP DEFAULT;\n'
                'ALTER TABLE "t" ALTER COLUMN "b" DROP DEFAULT;'
            ),
        )

    def test_two_ddl_statements_need_two_migrations(self) -> None:
        self.assertIn(
            "one DDL per migration",
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "a" integer NULL;\n'
                'CREATE INDEX CONCURRENTLY "t_a_idx" ON "t" ("a");'
            ),
        )

    def test_a_migration_that_alters_a_table_sets_the_lock_timeout(self) -> None:
        self.assertIn(
            "lock_timeout",
            self._problems(
                'ALTER TABLE "t" ADD COLUMN "a" integer NULL;', lock_timeout=False
            ),
        )

    def test_a_new_table_carries_its_own_index(self) -> None:
        self.assertEqual(
            self._problems(
                "SET lock_timeout = '5s';\n"
                'CREATE TABLE "fresh" ("id" integer NOT NULL PRIMARY KEY);\n'
                'CREATE INDEX "fresh_id_idx" ON "fresh" ("id");'
            ),
            "",
        )

    def test_the_migration_state_matches_the_models(self) -> None:
        out = StringIO()
        call_command("makemigrations", "--check", "--dry-run", stdout=out, stderr=out)
        self.assertIn("No changes detected", out.getvalue())


def _drop_the_leaked_prewindow_index() -> None:
    """Undo the one thing the round trip cannot: reversing the pre-window index build.

    The window migration attaches ``chapter_pos_idx`` as the deferrable ``chapter_pos_uniq``,
    and Postgres renames an index when a constraint takes it over, so reversing 0130 finds no
    ``chapter_pos_idx`` to drop. Re-applying 0130 then builds a second, *non*-deferrable
    unique index on the same columns, which would refuse the plain renumbering the deferrable
    constraint exists to allow. Prod never takes this path — the rollback keeps
    the pre-window migration applied and reverses only the window — so the test removes the
    duplicate to leave the schema a plain forward pass would leave.
    """
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE c.relname = 'chapter_pos_idx' "
            "AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = c.oid)"
        )
        if cur.fetchone():
            cur.execute("DROP INDEX chapter_pos_idx")


class NewMigrationsAreReversibleTests(TransactionTestCase):
    """Forward, backward, forward again on the test database: a rollback must work."""

    def test_the_new_migrations_roll_back_and_apply_again(self) -> None:
        from django.db.migrations.executor import MigrationExecutor

        names = _migration_names()
        before = (APP, LAST_V2_MIGRATION)
        after = (APP, names[-1])

        def migrate(target):
            executor = MigrationExecutor(connection)  # reloads the graph after a run
            executor.migrate([target])
            executor.loader.build_graph()
            return executor

        try:
            migrate(before)  # unapplies every new migration, reverse SQL included
            executor = migrate(after)
            self.assertIn(after, executor.loader.applied_migrations)
        finally:
            # Leave the database at the newest state for the other tests.
            MigrationExecutor(connection).migrate([after])
            _drop_the_leaked_prewindow_index()
