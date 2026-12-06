"""Loads site configurations from YAML files and looks them up by id or public key."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from threading import Lock

import yaml

from app.config import get_settings
from app.sites.schemas import SiteConfig

log = logging.getLogger(__name__)


class SiteRegistry:
    def __init__(self, sites_dir: Path):
        self.sites_dir = Path(sites_dir)
        self._sites: dict[str, SiteConfig] = {}
        self._lock = Lock()
        self.reload()

    @staticmethod
    def parse_file(path: Path) -> SiteConfig:
        raw = path.read_text(encoding="utf-8")
        raw = SiteRegistry._drop_old_page_limit(path, raw)
        # Allow "{PUBLIC_BASE_URL}" in YAML so a config works on any host/port.
        raw = raw.replace("{PUBLIC_BASE_URL}", get_settings().public_base_url.rstrip("/"))
        return SiteConfig.model_validate(yaml.safe_load(raw) or {})

    @staticmethod
    def _drop_old_page_limit(path: Path, raw: str) -> str:
        """Files created by "connect a site" in older versions got a page limit (500/3000) that cut big
        sites short. Sites are now crawled completely, so that old default is removed from the file."""
        if not raw.startswith("# Site configuration for"):
            return raw  # written by hand: respect it
        new = re.sub(r"(?m)^  max_pages: (?:500|3000)\n", "", raw)
        if new != raw:
            path.write_text(new, encoding="utf-8")
            log.info("%s: removed the old page limit, the whole site will be crawled", path.name)
        return new

    def reload(self) -> None:
        sites: dict[str, SiteConfig] = {}
        if self.sites_dir.exists():
            for path in sorted(self.sites_dir.glob("*.y*ml")):
                try:
                    site = self.parse_file(path)
                except Exception as exc:  # noqa: BLE001 - report and skip a broken file
                    log.error("Invalid site config %s: %s", path, exc)
                    continue
                if site.id in sites:
                    log.error("Duplicate site id %s in %s", site.id, path)
                    continue
                sites[site.id] = site
        with self._lock:
            self._sites = sites
        log.info("Loaded %d site(s): %s", len(sites), ", ".join(sites) or "-")

    def all(self) -> list[SiteConfig]:
        return list(self._sites.values())

    def get(self, site_id: str) -> SiteConfig | None:
        return self._sites.get(site_id)

    def by_public_key(self, key: str) -> SiteConfig | None:
        for s in self._sites.values():
            if s.public_key == key:
                return s
        return None

    def add(self, site: SiteConfig, persist: bool = True) -> Path | None:
        """Register a site at runtime (admin API / CLI). Returns the YAML path when persisted."""
        path = None
        if persist:
            self.sites_dir.mkdir(parents=True, exist_ok=True)
            path = self.sites_dir / f"{site.id}.yaml"
            header = (f"# Site configuration for {site.name}. Edit freely: departments, contact cards,\n"
                      "# metadata_rules and widget texts. Reload with POST /api/v1/admin/sites/reload.\n")
            path.write_text(header + yaml.safe_dump(site.model_dump(mode="json", exclude_none=True),
                                                    allow_unicode=True, sort_keys=False), encoding="utf-8")
            site = self.parse_file(path)  # resolves {PUBLIC_BASE_URL}
        with self._lock:
            self._sites[site.id] = site
        return path


    def remove(self, site_id: str) -> Path | None:
        """Unregisters a site and deletes its YAML file. Returns the deleted path, if any."""
        deleted = None
        if self.sites_dir.exists():
            for path in self.sites_dir.glob("*.y*ml"):
                try:
                    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                except Exception:  # noqa: BLE001
                    continue
                if data.get("id") == site_id:
                    path.unlink()
                    deleted = path
        with self._lock:
            self._sites.pop(site_id, None)
        return deleted


_registry: SiteRegistry | None = None


def get_registry() -> SiteRegistry:
    global _registry
    if _registry is None:
        _registry = SiteRegistry(get_settings().sites_dir)
    return _registry


def set_registry(registry: SiteRegistry) -> None:
    global _registry
    _registry = registry
