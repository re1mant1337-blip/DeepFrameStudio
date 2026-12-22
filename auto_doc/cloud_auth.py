"""Supabase email/OAuth authentication and per-user script backups.

Only the public Supabase publishable/anon key belongs in this desktop client.
The service-role key must never be used here; row-level security is enforced by
the SQL schema in ``database/supabase_schema.sql``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests


class CloudAuthError(RuntimeError):
    """Readable authentication/database error returned to the desktop UI."""


def save_provider_api_key(user_id: str, provider: str, api_key: str) -> None:
    """Keep stock-provider credentials in Windows Credential Manager, not cloud tables."""
    if not user_id.strip():
        raise CloudAuthError("Сначала войди в аккаунт.")
    try:
        import keyring
        service = f"DeepFrameStudio-Provider-{provider.strip().lower()}"
        if api_key.strip():
            keyring.set_password(service, user_id.strip(), api_key.strip())
        else:
            try:
                keyring.delete_password(service, user_id.strip())
            except keyring.errors.PasswordDeleteError:
                pass
    except Exception as exc:
        raise CloudAuthError(f"Не удалось безопасно сохранить API-ключ в хранилище Windows: {exc}") from exc


def get_provider_api_key(user_id: str, provider: str) -> str:
    if not user_id.strip():
        return ""
    try:
        import keyring
        return keyring.get_password(
            f"DeepFrameStudio-Provider-{provider.strip().lower()}", user_id.strip()
        ) or ""
    except Exception as exc:
        raise CloudAuthError(f"Не удалось прочитать API-ключ из хранилища Windows: {exc}") from exc


def _safe_url(url: str) -> str:
    value = url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise CloudAuthError("Введи полный HTTPS URL проекта Supabase (например, https://abc.supabase.co).")
    return value


class CloudAuthClient:
    """Small REST client for Supabase Auth and the RLS-protected script table."""

    keyring_service = "DeepFrameStudio-Supabase"

    def __init__(self, project_url: str, publishable_key: str, *, timeout: int = 20,
                 persist_session: bool = True):
        self.project_url = _safe_url(project_url)
        self.publishable_key = publishable_key.strip()
        if not self.publishable_key:
            raise CloudAuthError("Вставь publishable key (или legacy anon key) из настроек Supabase.")
        self.timeout = timeout
        self.persist_session = persist_session
        self.session: dict[str, Any] | None = None
        self.persistence_warning = ""

    @property
    def email(self) -> str:
        return str((self.session or {}).get("user", {}).get("email", ""))

    @property
    def user_id(self) -> str:
        return str((self.session or {}).get("user", {}).get("id", ""))

    def _headers(self, *, authenticated: bool = False, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"apikey": self.publishable_key, "Content-Type": "application/json"}
        token = (self.session or {}).get("access_token") if authenticated else None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif authenticated:
            raise CloudAuthError("Сначала войди в аккаунт.")
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _message(response: requests.Response) -> str:
        try:
            payload = response.json()
            message = (payload.get("msg") or payload.get("message") or payload.get("error_description")
                       or payload.get("error") or payload.get("hint"))
            if isinstance(message, str):
                return message
        except (ValueError, AttributeError):
            pass
        return response.text[:500] or f"HTTP {response.status_code}"

    def _request(self, method: str, endpoint: str, *, authenticated: bool = False,
                 json_body: dict[str, Any] | None = None, params: dict[str, str] | None = None,
                 extra_headers: dict[str, str] | None = None) -> Any:
        try:
            response = requests.request(
                method, f"{self.project_url}{endpoint}", params=params, json=json_body,
                headers=self._headers(authenticated=authenticated, extra=extra_headers),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise CloudAuthError(f"Не удалось связаться с Supabase: {exc}") from exc
        if not response.ok:
            error = CloudAuthError(f"Supabase ({response.status_code}): {self._message(response)}")
            error.status_code = response.status_code
            raise error
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    def _remember(self, session: dict[str, Any]) -> dict[str, Any]:
        if not session.get("access_token") or not session.get("refresh_token"):
            raise CloudAuthError("Сервис не вернул сессию. Проверь подтверждение почты в Supabase.")
        self.session = session
        if self.persist_session:
            try:
                self._store_refresh_token(str(session["refresh_token"]))
            except Exception as exc:
                # A keyring outage must not turn a successful login into a failure.
                self.persistence_warning = f"Сессия действует до закрытия программы; Windows не сохранила её: {exc}"
        return session

    def _store_refresh_token(self, token: str) -> None:
        try:
            import keyring
            keyring.set_password(self.keyring_service, self.project_url, token)
        except Exception as exc:
            # Never fall back to writing tokens to a plaintext config file.
            raise CloudAuthError(str(exc)) from exc

    def _forget_refresh_token(self) -> None:
        try:
            import keyring
            keyring.delete_password(self.keyring_service, self.project_url)
        except Exception:
            pass

    def restore_session(self) -> dict[str, Any] | None:
        """Refresh a session from Windows Credential Manager, if one exists."""
        try:
            import keyring
            refresh_token = keyring.get_password(self.keyring_service, self.project_url)
        except Exception as exc:
            raise CloudAuthError(f"Не удалось прочитать сохранённую сессию Windows: {exc}") from exc
        if not refresh_token:
            return None
        try:
            session = self._request("POST", "/auth/v1/token", params={"grant_type": "refresh_token"},
                                    json_body={"refresh_token": refresh_token})
            return self._remember(session)
        except CloudAuthError as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code is None or status_code == 429 or status_code >= 500:
                # Keep the saved credential on transient network/service errors.
                raise
            self._forget_refresh_token()
            return None

    def sign_up(self, email: str, password: str) -> dict[str, Any]:
        payload = self._request("POST", "/auth/v1/signup", json_body={"email": email.strip(), "password": password})
        if payload and payload.get("access_token"):
            return self._remember(payload)
        return payload or {}

    def sign_in(self, email: str, password: str) -> dict[str, Any]:
        payload = self._request("POST", "/auth/v1/token", params={"grant_type": "password"},
                                json_body={"email": email.strip(), "password": password})
        return self._remember(payload)

    def sign_in_oauth(self, provider: str = "google", *, timeout: int = 240) -> dict[str, Any]:
        """Open a configured OAuth provider and receive the Supabase PKCE callback."""
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        result: dict[str, str] = {}
        received = threading.Event()

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                if parsed.path != "/auth/callback":
                    self.send_error(404)
                    return
                code = query.get("code", [""])[0]
                error = query.get("error_description", query.get("error", [""]))[0]
                # Supabase owns and validates the OAuth provider state. PKCE binds
                # the returned one-time code to this process's verifier.
                if error:
                    result["error"] = error
                elif code:
                    result["code"] = code
                else:
                    result["error"] = "Провайдер не вернул код входа."
                body = ("<html><meta charset='utf-8'><title>DeepFrame Studio</title>"
                        "<body style='font:18px Segoe UI,sans-serif;padding:40px;background:#111219;color:white'>"
                        "Можно вернуться в DeepFrame Studio. Это окно браузера можно закрыть.</body></html>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                received.set()

            def log_message(self, format: str, *args: Any) -> None:
                return

        try:
            server = ThreadingHTTPServer(("127.0.0.1", 0), CallbackHandler)
        except OSError as exc:
            raise CloudAuthError(f"Не удалось открыть локальный порт для OAuth: {exc}") from exc
        server.timeout = 0.5
        port = server.server_address[1]
        redirect_to = f"http://127.0.0.1:{port}/auth/callback"
        query = urllib.parse.urlencode({
            "provider": provider, "redirect_to": redirect_to,
            "code_challenge": challenge, "code_challenge_method": "s256",
        })
        authorize_url = f"{self.project_url}/auth/v1/authorize?{query}"
        if not webbrowser.open(authorize_url):
            server.server_close()
            raise CloudAuthError("Не удалось открыть браузер для входа.")
        deadline = time.monotonic() + timeout
        try:
            while not received.is_set() and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()
        if not received.is_set():
            raise CloudAuthError("Время входа истекло. Нажми кнопку ещё раз.")
        if result.get("error"):
            raise CloudAuthError(result["error"])
        session = self._request("POST", "/auth/v1/token", params={"grant_type": "pkce"},
                                json_body={"auth_code": result["code"], "code_verifier": verifier})
        return self._remember(session)

    def sign_out(self) -> None:
        if self.session and self.session.get("access_token"):
            try:
                self._request("POST", "/auth/v1/logout", authenticated=True)
            finally:
                self.session = None
                self._forget_refresh_token()
        else:
            self.session = None
            self._forget_refresh_token()

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self._request(
            "GET", "/rest/v1/user_projects", authenticated=True,
            params={"select": "id,name,script,updated_at", "order": "updated_at.desc"},
        )
        if not isinstance(rows, list):
            raise CloudAuthError("Список облачных сценариев пришёл в неожиданном формате.")
        return rows

    def save_project(self, project_id: str, name: str, script: list[dict[str, Any]]) -> None:
        if not self.user_id:
            raise CloudAuthError("Сначала войди в аккаунт.")
        self._request(
            "POST", "/rest/v1/user_projects", authenticated=True,
            params={"on_conflict": "id"},
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
            json_body={"id": project_id, "owner_id": self.user_id, "name": name, "script": script},
        )

    def get_profile(self) -> dict[str, Any]:
        """Fetch the current user's profile from the RLS-protected profile table."""
        if not self.user_id:
            raise CloudAuthError("Сначала войди в аккаунт.")
        rows = self._request(
            "GET", "/rest/v1/user_profiles", authenticated=True,
            params={"select": "first_name,last_name,avatar_data", "user_id": f"eq.{self.user_id}", "limit": "1"},
        )
        return rows[0] if isinstance(rows, list) and rows else {}

    def save_profile(self, first_name: str, last_name: str, avatar_data: str = "") -> None:
        """Save a small (resized) base64 avatar and names for this account."""
        if not self.user_id:
            raise CloudAuthError("Сначала войди в аккаунт.")
        self._request(
            "POST", "/rest/v1/user_profiles", authenticated=True,
            params={"on_conflict": "user_id"},
            extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
            json_body={"user_id": self.user_id, "first_name": first_name[:80],
                       "last_name": last_name[:80], "avatar_data": avatar_data},
        )

    def _admin_rpc(self, function: str, params: dict[str, Any] | None = None) -> Any:
        """Call an admin-only RPC; every permission check is enforced in Postgres."""
        return self._request("POST", f"/rest/v1/rpc/{function}", authenticated=True,
                             json_body=params or {})

    def admin_list_accounts(self) -> list[dict[str, Any]]:
        rows = self._admin_rpc("admin_list_accounts")
        if not isinstance(rows, list):
            raise CloudAuthError("Список пользователей пришёл в неожиданном формате.")
        return rows

    def admin_list_projects(self) -> list[dict[str, Any]]:
        rows = self._admin_rpc("admin_list_projects")
        if not isinstance(rows, list):
            raise CloudAuthError("Список сценариев пришёл в неожиданном формате.")
        return rows

    def admin_update_project(self, project_id: str, name: str, script: list[dict[str, Any]]) -> None:
        self._admin_rpc("admin_update_project", {
            "p_project_id": project_id, "p_name": name, "p_script": script,
        })

    def admin_delete_project(self, project_id: str) -> None:
        self._admin_rpc("admin_delete_project", {"p_project_id": project_id})

    def admin_update_profile(self, user_id: str, first_name: str, last_name: str) -> None:
        self._admin_rpc("admin_update_profile", {
            "p_user_id": user_id, "p_first_name": first_name[:80], "p_last_name": last_name[:80],
        })


def cloud_error_text(exc: Exception) -> str:
    """Return a short, user-readable message without exposing request headers."""
    if isinstance(exc, CloudAuthError):
        return str(exc)
    return f"Облачная операция не выполнена: {exc}"
