"""Перенос строковой сессии Telethon в файл на постоянном диске."""
import hashlib
from pathlib import Path

from telethon.sessions import SQLiteSession, StringSession


def prepare_session(path: Path, session_string: str) -> SQLiteSession:
    """Файловая сессия path. Строка из окружения импортируется один раз и повторно
    только если её заменили: файл на диске может быть новее строки (смена DC)."""
    marker = path.with_suffix(".imported")
    session = SQLiteSession(str(path))
    if session_string:
        digest = hashlib.sha256(session_string.encode()).hexdigest()
        previous = marker.read_text() if marker.exists() else ""
        if digest != previous or not session.auth_key:
            try:
                source = StringSession(session_string)
            except Exception:
                session.close()
                raise ValueError("TELETHON_SESSION повреждена: создайте её заново (generate_session.py)") from None
            session.set_dc(source.dc_id, source.server_address, source.port)
            session.auth_key = source.auth_key
            session.save()
            marker.write_text(digest)
    # не кэшируем в файле сессии участников групп (username, имена, телефоны)
    session.save_entities = False
    path.chmod(0o600)
    return session
