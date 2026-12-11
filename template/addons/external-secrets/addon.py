from typing import Annotated, Self

from addons import Addon
from pydantic import StringConstraints, model_validator

# Bitwarden Secrets Manager: cluster and organization identifiers.
UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class ExternalSecrets(Addon):
    # Bitwarden cloud region; change all three together to self-host later.
    api_url: str = "https://api.bitwarden.com"
    identity_url: str = "https://identity.bitwarden.com"
    organization_id: Annotated[str, StringConstraints(pattern=UUID_PATTERN)] = ""
    project_id: Annotated[str, StringConstraints(pattern=UUID_PATTERN)] = ""
    # Machine-account access token with read access to the project. The one
    # secret that must exist before ESO runs, so it stays sops-encrypted.
    access_token: Annotated[str, StringConstraints(strip_whitespace=True)] = ""

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.enabled:
            for field in ("organization_id", "project_id", "access_token"):
                if not getattr(self, field):
                    raise ValueError(f"{field} is required when the add-on is enabled")
        return self
