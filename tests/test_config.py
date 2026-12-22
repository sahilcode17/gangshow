import bcrypt

from app.config import settings


def test_hosting_env_vars(monkeypatch):
    try:
        monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h:5432/db")
        monkeypatch.delenv("BASE_URL", raising=False)
        monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://gangshow.onrender.com/")
        monkeypatch.setenv("ADMIN_PASSWORD", "s3cret-pass")
        settings.reload()
        assert settings.database_url == "postgresql+psycopg2://u:p@h:5432/db"
        assert settings.base_url == "https://gangshow.onrender.com"
        assert bcrypt.checkpw(b"s3cret-pass", settings.admin_password_hash.encode())
        monkeypatch.setenv("BASE_URL", "https://comics.example.com")
        settings.reload()
        assert settings.base_url == "https://comics.example.com"
    finally:
        monkeypatch.undo()
        settings.reload()
