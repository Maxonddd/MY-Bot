"""Contact ("business") card shown to the visitor after hand-over (spec section 5).

Includes navigation links: Waze and public transport (Google Maps transit directions).
"""
from __future__ import annotations

from urllib.parse import quote

from app.sites.schemas import Department, localize


def build_contact_card(dep: Department | None, lang: str) -> dict | None:
    if dep is None or dep.contact_card is None:
        return None
    c = dep.contact_card
    card = {
        "department": localize(dep.name, lang),
        "name": c.name,
        "role": c.role,
        "phone": c.phone,
        "email": c.email or dep.email,
        "hours": c.hours,
        "address": c.address,
        "links": {},
    }
    if c.address:
        q = quote(c.address)
        card["links"]["waze"] = f"https://waze.com/ul?q={q}&navigate=yes"
        card["links"]["transit"] = f"https://www.google.com/maps/dir/?api=1&destination={q}&travelmode=transit"
    if c.phone:
        card["links"]["call"] = "tel:" + "".join(ch for ch in c.phone if ch.isdigit() or ch == "+")
    if card["email"]:
        card["links"]["mail"] = f"mailto:{card['email']}"
    return card
