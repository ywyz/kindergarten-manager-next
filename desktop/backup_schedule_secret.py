"""Machine-local, DPAPI-protected password for the automatic backup schedule.

The teacher may choose an encrypted automatic backup.  The password must then
survive application restarts without ever being written in clear text, and
without being visible to the page or to any status DTO.

This store is the same shape as the WebDAV endpoint store: the password is
protected with Windows DPAPI (current user, UI forbidden) before it is
written, the file lives in a restricted current-user directory, the final
write is a restricted temp file plus an atomic replace, and reading never
creates or modifies anything.  A file copied to another machine or Windows
user therefore degrades to "re-enter the password" instead of leaking a
usable secret.  A failure is always a controlled refusal; the host never
falls back to an unencrypted scheduled backup.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from pathlib import Path

from app.local import credentials

STORE_DIR_NAME = "backup-schedule-store"
SECRET_FILE_NAME = "backup-schedule-secret.json"
SECRET_VERSION = 1
MAX_SECRET_BYTES = 16 * 1024
MAX_PASSWORD_LENGTH = 1024
DPAPI_DESCRIPTION = "KindergartenManager scheduled backup password"


class ScheduleSecretError(RuntimeError):
    """Controlled schedule-secret refusal with a stable public code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _validate_password(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        raise ScheduleSecretError(
            "BACKUP_SCHEDULE_PASSWORD_REQUIRED", "请输入备份密码"
        )
    if len(raw) > MAX_PASSWORD_LENGTH:
        raise ScheduleSecretError(
            "BACKUP_SCHEDULE_PASSWORD_REQUIRED", "备份密码过长"
        )
    return raw


class ScheduleSecretStore:
    """Persist one DPAPI-protected schedule password."""

    def __init__(self, credential_root: str | Path):
        root = Path(credential_root)
        if not root.is_absolute():
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_INVALID", "备份计划凭据根必须是绝对路径"
            )
        self.credential_root = root
        self.store_dir = root / STORE_DIR_NAME
        self.secret_path = self.store_dir / SECRET_FILE_NAME

    def status(self) -> dict:
        """Display-safe state: never the password, never a length."""
        try:
            self._read()
        except ScheduleSecretError as exc:
            if exc.code == "BACKUP_SCHEDULE_PASSWORD_MISSING":
                return {"available": False, "reason": "missing"}
            return {"available": False, "reason": exc.code}
        except Exception:  # noqa: BLE001 - status must stay a value
            return {
                "available": False,
                "reason": "BACKUP_SCHEDULE_PASSWORD_UNREADABLE",
            }
        return {"available": True}

    @staticmethod
    def _binding_from_data(data: dict) -> dict | None:
        policy = data.get("policy_generation")
        if policy is None:
            # A legacy secret written before policy binding has no marker and
            # remains usable by legacy/current schedules.
            return None
        if (
            not isinstance(policy, str)
            or not 1 <= len(policy) <= 128
            or not isinstance(data.get("material_generation"), str)
            or not data.get("material_generation")
        ):
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE",
                "备份密码记录的策略绑定不合法",
            )
        return {
            "policy_generation": policy,
            "material_generation": str(data["material_generation"]),
        }

    def binding(self) -> dict | None:
        """Read-only policy binding metadata without decrypting the password."""
        return self._binding_from_data(self._read())

    def load_with_binding(self) -> tuple[str, dict | None]:
        """Return the protected password and its optional policy binding."""
        data = self._read()
        return self._decode(data), self._binding_from_data(data)

    def load(self) -> str:
        """Return the protected password or a controlled refusal."""
        return self._decode(self._read())

    def save(
        self,
        password: object,
        *,
        policy_generation: str | None = None,
    ) -> dict:
        secret = _validate_password(password)
        if policy_generation is not None and (
            not isinstance(policy_generation, str)
            or not 1 <= len(policy_generation) <= 128
        ):
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_INVALID", "备份计划策略代不合法"
            )
        protected = credentials._dpapi_protect(  # noqa: SLF001 - shared primitive
            secret.encode("utf-8"), DPAPI_DESCRIPTION
        )
        record = {
            "version": SECRET_VERSION,
            "secret": base64.b64encode(protected).decode("ascii"),
        }
        if policy_generation is not None:
            record["policy_generation"] = policy_generation
            record["material_generation"] = secrets.token_hex(16)
        payload = json.dumps(
            record,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        credentials._ensure_unmanaged_parents(self.credential_root)  # noqa: SLF001
        try:
            self._write(payload)
        except ScheduleSecretError:
            raise
        except Exception as exc:  # noqa: BLE001 - store boundary
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED", "无法保存备份密码"
            ) from exc
        loaded, loaded_binding = self.load_with_binding()
        if loaded != secret or (
            policy_generation is not None
            and (
                not isinstance(loaded_binding, dict)
                or loaded_binding.get("policy_generation") != policy_generation
            )
        ):
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED", "备份密码读回校验失败"
            )
        return self.status()

    def clear(self) -> None:
        """Remove only this store's own secret file."""
        path = self.secret_path
        try:
            if path.is_file():
                path.unlink()
        except OSError as exc:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED", "无法清除备份密码"
            ) from exc

    # -- private ---------------------------------------------------------
    def _read(self) -> dict:
        path = self.secret_path
        try:
            if not path.is_file():
                raise ScheduleSecretError(
                    "BACKUP_SCHEDULE_PASSWORD_MISSING", "尚未设置备份密码"
                )
            raw = path.read_bytes()
        except ScheduleSecretError:
            raise
        except OSError as exc:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "无法读取备份密码"
            ) from exc
        if len(raw) > MAX_SECRET_BYTES:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "备份密码记录超过上限"
            )
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "备份密码记录格式不正确"
            ) from exc
        if not isinstance(data, dict) or data.get("version") != SECRET_VERSION:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "备份密码记录版本不支持"
            )
        return data

    @staticmethod
    def _decode(data: dict) -> str:
        encoded = data.get("secret")
        if not isinstance(encoded, str):
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "本机保存的备份密码不可用"
            )
        try:
            blob = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE", "本机保存的备份密码不可用"
            ) from exc
        try:
            plain = credentials._dpapi_unprotect(blob)  # noqa: SLF001
            return plain.decode("utf-8")
        except Exception as exc:  # noqa: BLE001 - DPAPI refusal crosses machines
            raise ScheduleSecretError(
                "BACKUP_SCHEDULE_PASSWORD_UNREADABLE",
                "本机保存的备份密码不可用，请重新输入",
            ) from exc

    def _write(self, data: bytes) -> None:
        import ctypes
        import os

        owner_sid = credentials._validate_raw_aliases(self.secret_path)  # noqa: SLF001
        root_handle = credentials._ensure_managed_dir(  # noqa: SLF001
            self.credential_root, owner_sid
        )
        try:
            dir_handle = credentials._ensure_managed_dir(  # noqa: SLF001
                self.store_dir, owner_sid
            )
        except BaseException:
            credentials._kernel32.CloseHandle(root_handle)  # noqa: SLF001
            raise
        temp_path = self.store_dir / f".secret-{secrets.token_hex(8)}.json"
        sa = credentials._make_security_attributes(owner_sid)  # noqa: SLF001
        handle = credentials.INVALID_HANDLE_VALUE
        moved = False
        try:
            handle = credentials._kernel32.CreateFileW(  # noqa: SLF001
                str(temp_path),
                credentials.GENERIC_WRITE,  # noqa: SLF001
                0,
                ctypes.byref(sa),
                credentials.CREATE_NEW,  # noqa: SLF001
                credentials.FILE_ATTRIBUTE_NORMAL,  # noqa: SLF001
                None,
            )
            if handle == credentials.INVALID_HANDLE_VALUE:
                raise ScheduleSecretError(
                    "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED",
                    "无法创建备份密码临时文件",
                )
            written = ctypes.c_ulong(0)
            if not credentials._kernel32.WriteFile(  # noqa: SLF001
                handle, data, len(data), ctypes.byref(written), None
            ):
                raise ScheduleSecretError(
                    "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED", "备份密码写入失败"
                )
            if not credentials._kernel32.FlushFileBuffers(handle):  # noqa: SLF001
                raise ScheduleSecretError(
                    "BACKUP_SCHEDULE_PASSWORD_WRITE_FAILED", "备份密码刷盘失败"
                )
            credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            handle = credentials.INVALID_HANDLE_VALUE
            os.replace(temp_path, self.secret_path)
            moved = True
        finally:
            if handle != credentials.INVALID_HANDLE_VALUE:
                credentials._kernel32.CloseHandle(handle)  # noqa: SLF001
            credentials._free_sa(sa)  # noqa: SLF001
            credentials._kernel32.CloseHandle(dir_handle)  # noqa: SLF001
            credentials._kernel32.CloseHandle(root_handle)  # noqa: SLF001
            if not moved:
                try:
                    temp_path.unlink()
                except OSError:
                    pass


__all__ = [
    "ScheduleSecretError",
    "ScheduleSecretStore",
    "SECRET_VERSION",
]
