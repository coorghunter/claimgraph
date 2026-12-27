import getpass
import secrets
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.exc import SQLAlchemyError

from app.auth.models import AdminAccountUnavailableError, InvalidAccountError
from app.auth.repository import SQLAlchemyIdentityRepository
from app.auth.service import IdentityService
from app.core.config import Settings
from app.persistence import create_postgres_engine


def main() -> None:
    settings = Settings()
    if settings.environment == "production":
        raise SystemExit("Admin password recovery is disabled in production")
    if settings.database_url is None:
        raise SystemExit("CLAIMGRAPH_DATABASE_URL must be configured")

    username = input("Admin username: ")
    password = getpass.getpass("New password: ")
    confirmation = getpass.getpass("Confirm new password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match")

    try:
        engine = create_postgres_engine(
            settings.database_url.get_secret_value()
        )
    except (ValueError, SQLAlchemyError):
        raise SystemExit("Unable to configure PostgreSQL persistence") from None

    signing_secret = (
        settings.auth_token_signing_secret.get_secret_value()
        if settings.auth_token_signing_secret is not None
        else secrets.token_urlsafe(48)
    )
    try:
        identity_service = IdentityService(
            SQLAlchemyIdentityRepository(engine),
            signing_secret,
            settings.auth_access_token_lifetime_seconds,
        )
        identity_service.reset_admin_password(username, password)
    except AdminAccountUnavailableError:
        raise SystemExit(
            "An active Admin account with that username was not found"
        ) from None
    except InvalidAccountError:
        raise SystemExit("Password does not meet the account requirements") from None
    except SQLAlchemyError:
        raise SystemExit(
            "Unable to access the identity database; apply migrations first"
        ) from None
    finally:
        engine.dispose()

    print("Admin password reset. Existing sessions have been invalidated.")


if __name__ == "__main__":
    main()
