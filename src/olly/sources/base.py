from __future__ import annotations

from collections.abc import Awaitable
from typing import Protocol

from olly.models import Listing


class ListingSource(Protocol):
    name: str

    def fetch_listings(self) -> list[Listing] | Awaitable[list[Listing]]:
        ...
