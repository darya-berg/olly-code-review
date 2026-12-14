from __future__ import annotations

from pathlib import Path

import requests
from bs4 import BeautifulSoup

from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.sources.komo import DEFAULT_HEADERS
from olly.sources.yad2_apify import DEFAULT_OUTPUT_DIR, DEFAULT_USAGE_DIR, Yad2ApifyProvider
from olly.sources.yad2_json import Yad2JsonSource
from olly.sources.yad2_playwright import Yad2PlaywrightProvider


BASE_URL = "https://www.yad2.co.il"
RENT_PATH = "/realestate/rent"
YAD2_START_URLS_BY_CITY = {
    "Tel Aviv": "https://www.yad2.co.il/realestate/rent?topArea=2&area=1&city=5000",
    "Haifa": "https://www.yad2.co.il/realestate/rent?topArea=25&area=5&city=4000",
    "Bat Yam": "https://www.yad2.co.il/realestate/rent?topArea=2&area=11&city=6200",
    "Ramat Gan": "https://www.yad2.co.il/realestate/rent?topArea=2&area=1&city=8600",
    "Givatayim": "https://www.yad2.co.il/realestate/rent?topArea=2&area=1&city=6300",
    "Herzliya": "https://www.yad2.co.il/realestate/rent?topArea=19&area=42&city=6400",
    "Holon": "https://www.yad2.co.il/realestate/rent?topArea=2&area=11&city=6600",
    "Petah Tikva": "https://www.yad2.co.il/realestate/rent?topArea=2&area=3&city=7900",
    "Netanya": "https://www.yad2.co.il/realestate/rent?topArea=19&area=17&city=7400",
    "Jerusalem": "https://www.yad2.co.il/realestate/rent?topArea=100&area=7&city=3000",
    "Rishon LeZion": "https://www.yad2.co.il/realestate/rent?topArea=2&area=11&city=8300",
    "Rehovot": "https://www.yad2.co.il/realestate/rent?topArea=8&area=10&city=8400",
    "Ashdod": "https://www.yad2.co.il/realestate/rent?topArea=8&area=12&city=70",
    "Ashkelon": "https://www.yad2.co.il/realestate/rent?topArea=8&area=12&city=7100",
    "Beer Sheva": "https://www.yad2.co.il/realestate/rent?city=9000",
    "Kfar Saba": "https://www.yad2.co.il/realestate/rent?topArea=19&area=42&city=6900",
    "Ra'anana": "https://www.yad2.co.il/realestate/rent?topArea=19&area=42&city=8700",
    "Hadera": "https://www.yad2.co.il/realestate/rent?topArea=19&area=15&city=6500",
    "Eilat": "https://www.yad2.co.il/realestate/rent?topArea=43&area=24&city=2600",
    "Nahariya": "https://www.yad2.co.il/realestate/rent?topArea=25&area=68&city=9100",
    "Tiberias": "https://www.yad2.co.il/realestate/rent?topArea=25&area=14&city=6700",
    "Kiryat Yam": "https://www.yad2.co.il/realestate/rent?topArea=25&area=6&city=9600",
    "Kiryat Motzkin": "https://www.yad2.co.il/realestate/rent?topArea=25&area=6&city=8200",
    "Kiryat Bialik": "https://www.yad2.co.il/realestate/rent?topArea=25&area=6&city=9500",
    "Kiryat Ata": "https://www.yad2.co.il/realestate/rent?topArea=25&area=6&city=6800",
}


class Yad2Source:
    name = "yad2"

    def __init__(
        self,
        city_name: str = "Tel Aviv",
        area_name: str | None = None,
        max_results: int = 20,
        import_path: Path | None = None,
        provider: str = "direct",
        apify_token: str | None = None,
        apify_actor: str = "swerve/yad2-scraper",
        apify_category: str = "realestate-rent",
        apify_sort_by: str = "newest",
        daily_max_results: int = 1000,
        output_dir: Path | None = None,
        usage_dir: Path | None = None,
        timeout_seconds: int = 300,
        playwright_wait_ms: int = 5000,
        playwright_scrolls: int = 2,
        playwright_detail_enrich_limit: int = 3,
        playwright_headless: bool = True,
        playwright_proxy_server: str | None = None,
        playwright_proxy_username: str | None = None,
        playwright_proxy_password: str | None = None,
        search_url: str | None = None,
        neighborhood_id: str | None = None,
    ) -> None:
        self.city_name = city_name
        self.area_name = area_name
        self.max_results = max_results
        self.import_path = import_path
        self.provider = provider
        self.apify_token = apify_token
        self.apify_actor = apify_actor
        self.apify_category = apify_category
        self.apify_sort_by = apify_sort_by
        self.daily_max_results = daily_max_results
        self.output_dir = output_dir
        self.usage_dir = usage_dir
        self.timeout_seconds = timeout_seconds
        self.playwright_wait_ms = playwright_wait_ms
        self.playwright_scrolls = playwright_scrolls
        self.playwright_detail_enrich_limit = playwright_detail_enrich_limit
        self.playwright_headless = playwright_headless
        self.playwright_proxy_server = playwright_proxy_server
        self.playwright_proxy_username = playwright_proxy_username
        self.playwright_proxy_password = playwright_proxy_password
        self.search_url = search_url
        self.neighborhood_id = neighborhood_id
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    @property
    def confirms_live_presence(self) -> bool:
        return self.provider in {"apify", "playwright"} or self.import_path is None

    def fetch_listings(self) -> list[Listing]:
        if self.provider == "apify":
            if not self.apify_token:
                raise RuntimeError("OLLY_YAD2_PROVIDER=apify requires OLLY_APIFY_TOKEN or APIFY_TOKEN.")
            provider = Yad2ApifyProvider(
                token=self.apify_token,
                actor=self.apify_actor,
                category=self.apify_category,
                location=self.city_name,
                sort_by=self.apify_sort_by,
                max_results=self.max_results,
                daily_max_results=self.daily_max_results,
                output_dir=self.output_dir or DEFAULT_OUTPUT_DIR,
                usage_dir=self.usage_dir or DEFAULT_USAGE_DIR,
                timeout_seconds=self.timeout_seconds,
                start_urls=[self.search_url] if self.search_url else _start_urls_for_city(self.city_name),
                output_label=self.neighborhood_id,
            )
            output_path, _, _ = provider.collect()
            listings = Yad2JsonSource(output_path).fetch_listings()
            listings = self._filter_requested_city(listings)
            if self.neighborhood_id:
                listings = [listing for listing in listings if listing.location_neighborhood_id == self.neighborhood_id]
            return listings[: self.max_results]

        if self.provider == "playwright":
            provider = Yad2PlaywrightProvider(
                location=self.city_name,
                max_results=self.max_results,
                daily_max_results=self.daily_max_results,
                output_dir=self.output_dir or DEFAULT_OUTPUT_DIR,
                usage_dir=self.usage_dir or DEFAULT_USAGE_DIR,
                timeout_seconds=self.timeout_seconds,
                start_urls=_start_urls_for_city(self.city_name),
                headless=self.playwright_headless,
                wait_ms=self.playwright_wait_ms,
                scrolls=self.playwright_scrolls,
                detail_enrich_limit=self.playwright_detail_enrich_limit,
                proxy_server=self.playwright_proxy_server,
                proxy_username=self.playwright_proxy_username,
                proxy_password=self.playwright_proxy_password,
            )
            output_path, _, _ = provider.collect()
            listings = Yad2JsonSource(output_path).fetch_listings()
            return self._filter_requested_city(listings)[: self.max_results]

        if self.import_path:
            listings = Yad2JsonSource(self.import_path).fetch_listings()
            return self._filter_requested_city(listings)[: self.max_results]

        response = self.session.get(
            f"{BASE_URL}{RENT_PATH}",
            params=self._search_params(),
            timeout=30,
        )
        response.raise_for_status()
        _raise_if_blocked(response.text)

        soup = BeautifulSoup(response.text, "html.parser")
        next_data = soup.select_one("#__NEXT_DATA__")
        if not next_data or not next_data.string:
            raise RuntimeError(
                "Yad2 HTML did not include a parseable listing payload. "
                "Use OLLY_YAD2_JSON_IMPORT_PATH for a small exported JSON batch."
            )

        raise RuntimeError(
            "Direct Yad2 HTML fetch reached the site but no MVP-safe parser is implemented for this payload yet. "
            "Use OLLY_YAD2_JSON_IMPORT_PATH for the first beta-safe Yad2 run."
        )

    def _search_params(self) -> dict[str, str]:
        params = {}
        if self.city_name:
            params["city"] = self.city_name
        if self.area_name:
            params["area"] = self.area_name
        return params

    def _filter_requested_city(self, listings: list[Listing]) -> list[Listing]:
        requested_location = normalize_location_text(self.city_name)
        if not requested_location.city_id and not requested_location.city:
            return listings
        return [
            listing
            for listing in listings
            if _matches_requested_city(
                listing,
                city_id=requested_location.city_id,
                city=requested_location.city,
            )
        ]


def _raise_if_blocked(html: str) -> None:
    lowered = html.lower()
    if "shieldsquare captcha" in lowered or "validate.perfdrive.com" in lowered:
        raise RuntimeError(
            "Yad2 direct fetch was blocked by ShieldSquare Captcha. "
            "Direct mode does not use cookies, browser profiles, secrets, or aggressive scraping. "
            "For launch-volume collection, use OLLY_YAD2_PROVIDER=apify with daily caps."
        )


def _start_urls_for_city(city_name: str) -> list[str]:
    url = YAD2_START_URLS_BY_CITY.get(city_name)
    return [url] if url else []


def _matches_requested_city(listing: Listing, *, city_id: str | None, city: str | None) -> bool:
    if city_id and listing.location_city_id:
        return listing.location_city_id == city_id

    if not listing.city:
        return False

    listing_location = normalize_location_text(listing.city)
    if city_id and listing_location.city_id:
        return listing_location.city_id == city_id
    if city and listing_location.city:
        return listing_location.city == city
    return city is not None and listing.city == city
