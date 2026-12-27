import getpass
import secrets

from sqlalchemy.exc import SQLAlchemyError

from app.auth.models import InitialAdminAlreadyExistsError
from app.auth.repository import SQLAlchemyIdentityRepository
from app.auth.service import IdentityService
from app.core.config import Settings
from app.persistence import create_postgres_engine


def main() -> None:
    settings = Settings()
    if settings.database_url is None:
        raise SystemExit("CLAIMGRAPH_DATABASE_URL must be configured")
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
    identity_service = IdentityService(
        SQLAlchemyIdentityRepository(engine),
        signing_secret,
        settings.auth_access_token_lifetime_seconds,
    )
    username = input("Initial administrator username: ")
    password = getpass.getpass("Initial administrator password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise SystemExit("Passwords do not match")
    try:
        identity_service.bootstrap_admin(username, password)
    except InitialAdminAlreadyExistsError:
        raise SystemExit(
            "An account already exists; use an existing administrator"
        ) from None
    except SQLAlchemyError:
        raise SystemExit(
            "Unable to access the identity database; apply migrations first"
        ) from None
    finally:
        engine.dispose()
    print("Initial administrator created.")


if __name__ == "__main__":
    main()
