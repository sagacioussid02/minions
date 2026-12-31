"""Who the operator is, for emails that go to the operator only.

``MINIONS_OWNER_EMAIL`` wins. The product repo's ``config/portfolio.yaml``
carries a placeholder owner, so its dispatcher has to be told the real
address; without the override it would log in to Gmail as the placeholder
and every operator email from it would fail. Otherwise the portfolio's
``owner``, as before.
"""

from __future__ import annotations

import os
from pathlib import Path

OWNER_ENV = "MINIONS_OWNER_EMAIL"
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net")


def operator_email(config_path: Path | None = None) -> str | None:
    """The operator's address, or None when only a placeholder is known."""
    address = os.environ.get(OWNER_ENV, "").strip()
    if not address:
        address = _portfolio_owner(config_path)
    if not address or address.rsplit("@", 1)[-1].lower() in PLACEHOLDER_DOMAINS:
        return None
    return address


def _portfolio_owner(config_path: Path | None) -> str:
    from minions.config.portfolio import load_portfolio_config

    path = config_path or Path(__file__).resolve().parents[3] / "config" / "portfolio.yaml"
    try:
        return load_portfolio_config(path).owner
    except (OSError, ValueError):
        return ""
