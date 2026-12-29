import os
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

import psycopg

from scripts import provision_local_db as db


class ProvisioningTests(TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / "secrets"
        self.directory.mkdir(mode=0o700)
        self.admin = self.directory / "postgres_password.txt"
        self.app, self.migrator = [
            self.directory / f"{role}_password.txt" for role in db.ROLES
        ]
        self.write_fixture(self.admin, b"a" * 64)
        self.generate = self.enterContext(
            patch.object(db, "token_hex", side_effect=["b" * 64, "c" * 64])
        )
        self.run = self.enterContext(patch.object(subprocess, "run", autospec=True))
        self.connect = self.enterContext(patch.object(psycopg, "connect"))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.errors = self.enterContext(redirect_stderr(StringIO()))

    @staticmethod
    def write_fixture(path: Path, data: bytes) -> None:
        path.write_bytes(data)
        path.chmod(0o600)

    def test_creates_distinct_credentials_once_and_preserves_existing_files(
        self,
    ) -> None:
        db.ensure_passwords(self.directory)
        self.assertEqual(self.app.read_bytes(), b"b" * 64)
        self.assertEqual(self.migrator.read_bytes(), b"c" * 64)
        db.ensure_passwords(self.directory)
        self.assertEqual(self.generate.call_args_list, [call(32), call(32)])
        self.assertEqual(self.admin.read_bytes(), b"a" * 64)
        if os.name == "posix":
            self.assertEqual(self.app.stat().st_mode & 0o777, 0o600)

    def test_resumes_with_one_existing_credential(self) -> None:
        self.write_fixture(self.app, b"d" * 64)
        db.ensure_passwords(self.directory)
        self.assertEqual(self.app.read_bytes(), b"d" * 64)
        self.assertEqual(self.migrator.read_bytes(), b"b" * 64)
        self.generate.assert_called_once_with(32)

    def test_interrupted_write_cannot_start_login_assignment(self) -> None:
        self.mock_activation()
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            db.activate(apply=True)
        self.conn.pgconn.change_password.assert_not_called()
        self.final.assert_not_called()
        self.assertEqual(self.app.read_bytes(), b"b" * 64)
        self.assertFalse(self.migrator.exists())
        self.generate.side_effect = ["d" * 64]
        db.ensure_passwords(self.directory)
        self.assertEqual(self.app.read_bytes(), b"b" * 64)
        self.assertEqual(self.migrator.read_bytes(), b"d" * 64)

    def test_assignment_requires_a_live_transaction(self) -> None:
        conn = self.connect.return_value
        conn.info.transaction_status = psycopg.pq.TransactionStatus.IDLE
        with self.assertRaises(RuntimeError):
            db.assign_logins(conn, {})
        conn.pgconn.change_password.assert_not_called()
        conn.execute.assert_not_called()

    def test_missing_administrator_cannot_create_credentials(self) -> None:
        self.admin.unlink()
        with self.assertRaises(ValueError):
            db.ensure_passwords(self.directory)
        self.generate.assert_not_called()
        self.assertFalse(self.app.exists())

    def test_invalid_or_duplicate_existing_files_block_all_writes(self) -> None:
        for data in (
            b"",
            b"b" * 63,
            b"c" * 65,
            b"b" * 64 + b"\n",
            b"G" * 64,
            b"a" * 64,
        ):
            with self.subTest(length=len(data)):
                self.write_fixture(self.migrator, data)
                with self.assertRaises(ValueError):
                    db.ensure_passwords(self.directory)
                self.assertEqual(self.migrator.read_bytes(), data)
        self.generate.assert_not_called()
        self.assertFalse(self.app.exists())

    def test_duplicate_generated_value_cannot_leave_a_partial_pair(self) -> None:
        self.generate.side_effect = ["b" * 64, "b" * 64]
        with self.assertRaises(ValueError):
            db.ensure_passwords(self.directory)
        self.assertFalse(self.app.exists())
        self.assertFalse(self.migrator.exists())

    def test_concurrent_creator_cannot_be_overwritten(self) -> None:
        def race(size: int) -> str:
            if not self.app.exists():
                self.write_fixture(self.app, b"d" * 64)
                return "b" * 64
            return "c" * 64

        self.generate.side_effect = race
        with self.assertRaises(FileExistsError):
            db.ensure_passwords(self.directory)
        self.assertEqual(self.app.read_bytes(), b"d" * 64)
        self.assertFalse(self.migrator.exists())

    def test_changed_file_identity_is_rejected_before_read(self) -> None:
        replacement = self.root / "other.txt"
        self.write_fixture(replacement, b"d" * 64)
        with (
            patch.object(os, "fstat", return_value=replacement.stat()),
            self.assertRaises(ValueError),
        ):
            db.ensure_passwords(self.directory)
        self.generate.assert_not_called()

    def test_rejects_hard_links(self) -> None:
        original = self.root / "original.txt"
        self.write_fixture(original, b"d" * 64)
        try:
            self.app.hardlink_to(original)
        except OSError as exc:
            self.skipTest(f"Hard links unavailable ({exc.errno})")
        with self.assertRaises(ValueError):
            db.ensure_passwords(self.directory)
        self.generate.assert_not_called()

    def test_rejects_dangling_symlinks(self) -> None:
        try:
            self.app.symlink_to(self.root / "missing")
        except OSError:
            # Windows may deny symlink creation without Developer Mode.
            if os.name != "nt":
                raise
            link = Mock(st_mode=stat.S_IFLNK, st_nlink=1)
            with (
                patch.object(Path, "lstat", return_value=link),
                self.assertRaises(ValueError),
            ):
                db._read_credential(self.app)
        else:
            with self.assertRaises(ValueError):
                db.ensure_passwords(self.directory)
        self.generate.assert_not_called()

    def test_rejects_publicly_readable_credentials(self) -> None:
        if os.name == "posix":
            self.admin.chmod(0o644)
        else:
            # Exercise the POSIX policy without changing the host's ACLs.
            system = self.enterContext(patch.object(db, "os"))
            system.name = "posix"
            system.getuid.return_value = 42
            info = Mock(st_mode=stat.S_IFREG | 0o644, st_nlink=1, st_uid=42)
            self.enterContext(patch.object(Path, "lstat", return_value=info))
        with self.assertRaises(ValueError):
            db._read_credential(self.admin)

    def test_final_inspection_must_still_target_the_same_cluster(self) -> None:
        self.run.return_value.stdout = "999\nROLES_ENABLED"
        with self.assertRaises(RuntimeError):
            db.inspect_state(expected_cluster="123")
        self.run.return_value.stdout = "123\nROLES_ENABLED"
        self.assertEqual(db.inspect_state(expected_cluster="123"), "ROLES_ENABLED")

    def test_inspection_accepts_only_one_known_state(self) -> None:
        self.run.return_value.stdout = "123\nROLES_DISABLED\n"
        self.assertEqual(db.inspect_state(), "ROLES_DISABLED")
        self.assertIn("BEGIN READ ONLY", self.run.call_args.kwargs["input"])
        for response in (
            "",
            "123\nUNKNOWN",
            "123\nABSENT\nROLES_DISABLED",
            "x\nABSENT",
        ):
            with self.subTest(response=response), self.assertRaises(RuntimeError):
                self.run.return_value.stdout = response
                db.inspect_state()

    def test_bootstrap_locks_checks_and_verifies_before_transaction_end(self) -> None:
        for apply, finish in ((False, "ROLLBACK;"), (True, "COMMIT;")):
            sql = db.bootstrap_sql(expected_cluster="123", apply=apply)
            self.assertTrue(sql.strip().startswith("BEGIN;"))
            self.assertLess(
                sql.index("pg_advisory_xact_lock"), sql.index("IF observed")
            )
            self.assertLess(
                sql.index("IF observed = 'ABSENT'"), sql.index("CREATE ROLE")
            )
            self.assertLess(
                sql.index("Bootstrap verification failed"), sql.index(finish)
            )
            self.assertIn("BEGIN READ ONLY;", sql.split(finish)[1])
            self.assertTrue(sql.rstrip().endswith("ROLLBACK;"))
            self.assertIn("WITH INHERIT FALSE, SET TRUE, ADMIN FALSE", sql)
            self.assertNotIn("ALTER ROLE", sql)

    def test_bootstrap_binds_the_inspected_cluster_before_ddl(self) -> None:
        sql = db.bootstrap_sql(expected_cluster="123", apply=True)
        self.assertLess(sql.index(db.CLUSTER_SQL), sql.index("CREATE ROLE"))
        self.assertIn("IS DISTINCT FROM '123'", sql)
        for invalid in ("", "123'", "123\n", "²"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                db.bootstrap_sql(expected_cluster=invalid)

    def test_login_modes_stop_before_external_calls_when_access_denied(self) -> None:
        for flag in ("--rehearse-logins", "--activate-logins"):
            with (
                patch.object(sys, "argv", ["provision", flag]),
                patch.object(db, "ROOT", self.root),
                patch.object(os, "open", side_effect=PermissionError("private")),
                self.assertRaises(SystemExit) as error,
            ):
                db.main()
            self.assertNotIn("private", str(error.exception))
        self.run.assert_not_called()
        self.connect.assert_not_called()
        self.generate.assert_not_called()

    def test_rehearsal_checks_rollback_and_refuses_unsafe_states(self) -> None:
        with patch.object(sys, "argv", ["provision", "--rehearse"]):
            self.run.return_value.stdout = "123\nPARTIAL"
            with self.assertRaises(SystemExit):
                db.main()
            self.run.assert_called_once()
            self.run.side_effect = [
                subprocess.CompletedProcess([], 0, "123\nABSENT"),
                subprocess.CompletedProcess([], 0, "ROLES_DISABLED\nABSENT"),
            ]
            db.main()
            self.assertIn("ROLLBACK;", self.run.call_args.kwargs["input"])
            self.assertIn("After rollback: ABSENT", self.output.getvalue())
        self.generate.assert_not_called()

    def test_invalid_cli_arguments_do_not_run_or_echo_input(self) -> None:
        for args in (
            ["--rehe"],
            ["--rehearse", "--rehearse-logins"],
            ["synthetic-private"],
        ):
            with (
                patch.object(sys, "argv", ["provision", *args]),
                self.assertRaises(SystemExit) as error,
            ):
                db.main()
            self.assertEqual(error.exception.code, 2)
        self.assertNotIn("synthetic-private", self.errors.getvalue())
        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_sql_failure_is_reported_without_subprocess_diagnostics(self) -> None:
        self.run.side_effect = subprocess.CalledProcessError(1, ["synthetic-private"])
        with (
            patch.object(sys, "argv", ["provision"]),
            self.assertRaises(SystemExit) as error,
        ):
            db.main()
        self.assertTrue(self.run.call_args.kwargs["capture_output"])
        self.assertNotIn("synthetic-private", str(error.exception))

    def mock_activation(self) -> None:
        self.enterContext(patch.object(db, "ROOT", self.root))
        self.sql = self.enterContext(patch.object(db, "run_sql", return_value=["123"]))
        self.conn = self.connect.return_value.__enter__.return_value
        self.conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS
        self.conn.execute.return_value.fetchone.side_effect = [
            ("123",),
            ("ROLES_DISABLED",),
            ("ROLES_ENABLED",),
        ]
        self.final = self.enterContext(
            patch.object(db, "inspect_state", return_value="ROLES_DISABLED")
        )

    def test_login_rehearsal_uses_scram_and_never_creates_files(self) -> None:
        self.mock_activation()
        db.activate()
        self.assertEqual(self.connect.call_args.kwargs["require_auth"], "scram-sha-256")
        self.conn.transaction.assert_called_once_with(force_rollback=True)
        self.conn.execute.assert_any_call(
            "SET LOCAL password_encryption = 'scram-sha-256'"
        )
        self.assertEqual(self.conn.pgconn.change_password.call_count, 2)
        self.assertEqual(list(self.directory.iterdir()), [self.admin])
        self.run.assert_not_called()
        self.final.assert_called_once_with(expected_cluster="123")

    def test_activation_aborts_if_an_ignore_check_fails(self) -> None:
        self.mock_activation()
        self.run.side_effect = subprocess.CalledProcessError(1, ["git"])
        with self.assertRaises(subprocess.CalledProcessError):
            db.activate(apply=True)
        self.generate.assert_not_called()
        self.conn.pgconn.change_password.assert_not_called()
        self.final.assert_not_called()

    def test_denied_role_file_aborts_transaction_before_any_assignment(self) -> None:
        self.mock_activation()
        read = db._read_credential

        def deny_migrator(path: Path) -> bytes:
            if path == self.migrator:
                raise PermissionError("synthetic-private")
            return read(path)

        with (
            patch.object(db, "_read_credential", side_effect=deny_migrator),
            patch.object(sys, "argv", ["provision", "--activate-logins"]),
            self.assertRaises(SystemExit) as error,
        ):
            db.main()
        self.assertNotIn("synthetic-private", str(error.exception))
        self.assertIs(
            self.conn.transaction.return_value.__exit__.call_args.args[0],
            PermissionError,
        )
        self.generate.assert_not_called()
        self.conn.pgconn.change_password.assert_not_called()
        self.assertFalse(self.app.exists())
        self.final.assert_not_called()

    def test_activation_rejects_bad_admin_before_authentication(self) -> None:
        self.mock_activation()
        self.write_fixture(self.admin, b"invalid")
        with self.assertRaises(ValueError):
            db.activate()
        self.connect.assert_not_called()

    def test_activation_refuses_wrong_cluster_or_any_unsafe_state(self) -> None:
        self.mock_activation()
        for row in [("999",)] + [
            (s,) for s in sorted(db.KNOWN_STATES - {"ROLES_DISABLED"})
        ]:
            with self.subTest(row=row), self.assertRaises(RuntimeError):
                results = [row] if row == ("999",) else [("123",), row]
                self.conn.execute.return_value.fetchone.side_effect = results
                db.activate(apply=True)
        self.conn.pgconn.change_password.assert_not_called()
        self.run.assert_not_called()
        self.generate.assert_not_called()

    def test_persistent_path_uses_validated_files_and_verifies_commit(self) -> None:
        self.mock_activation()
        self.final.return_value = "ROLES_ENABLED"
        db.activate(apply=True)
        self.conn.transaction.assert_called_once_with(force_rollback=False)
        self.assertEqual(
            [c.args[0][-1] for c in self.run.call_args_list],
            [f"secrets/{p.name}" for p in (self.admin, self.app, self.migrator)],
        )
        statements = [c.args[0] for c in self.conn.execute.call_args_list]
        self.assertLess(
            statements.index("SELECT pg_advisory_xact_lock(20468, 264)"),
            statements.index(db.STATE_SQL),
        )
        self.assertEqual(
            statements[-3:],
            [
                "ALTER ROLE distrisuite_app LOGIN",
                "ALTER ROLE distrisuite_migrator LOGIN",
                db.STATE_SQL,
            ],
        )
        self.assertEqual(
            self.conn.pgconn.change_password.call_args_list,
            [
                call(role.encode(), path.read_bytes())
                for role, path in zip(db.ROLES, (self.app, self.migrator), strict=True)
            ],
        )
        self.final.assert_called_once_with(expected_cluster="123")

    def test_failure_after_file_creation_preserves_credentials_for_retry(self) -> None:
        self.mock_activation()
        self.conn.execute.return_value.fetchone.side_effect = [
            ("123",),
            ("ROLES_DISABLED",),
            ("ROLE_DRIFT",),
        ]
        with self.assertRaises(RuntimeError):
            db.activate(apply=True)
        self.final.assert_not_called()
        self.assertIs(
            self.conn.transaction.return_value.__exit__.call_args.args[0], RuntimeError
        )
        db.ensure_passwords(self.directory)
        self.assertEqual(self.generate.call_count, 2)
        self.assertEqual(
            (self.app.read_bytes(), self.migrator.read_bytes()), (b"b" * 64, b"c" * 64)
        )

    def test_inconsistent_final_state_is_not_retried(self) -> None:
        self.mock_activation()
        self.final.return_value = "PARTIAL"
        with self.assertRaises(RuntimeError):
            db.activate()
        self.connect.assert_called_once()
        self.final.assert_called_once()

    def test_assignment_failure_exits_transaction_without_enabling_logins(self) -> None:
        self.mock_activation()
        failure = psycopg.OperationalError("synthetic-private")
        self.conn.pgconn.change_password.side_effect = [None, failure]
        with (
            patch.object(sys, "argv", ["provision", "--rehearse-logins"]),
            self.assertRaises(SystemExit) as error,
        ):
            db.main()
        self.assertNotIn(
            "synthetic-private",
            str(error.exception) + self.errors.getvalue() + self.output.getvalue(),
        )
        self.assertIs(
            self.conn.transaction.return_value.__exit__.call_args.args[1], failure
        )
        self.assertFalse(
            any("ALTER ROLE" in c.args[0] for c in self.conn.execute.call_args_list)
        )
        self.final.assert_not_called()
