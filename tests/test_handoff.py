import pytest

from app.handoff.contact_card import build_contact_card
from app.handoff.router import route
from app.handoff.tickets import ContactDetails, valid_israeli_id
from app.handoff.triggers import is_explicit_request, is_frustrated, sentiment_score


@pytest.mark.parametrize("text", ["אני רוצה לדבר עם נציג", "תעביר אותי לבן אדם", "I want to talk to a person",
                                  "can I speak with a human?", "representative please"])
def test_explicit_request(text):
    assert is_explicit_request(text)


@pytest.mark.parametrize("text", ["מה שעות הפתיחה של הספרייה?", "How much is tuition?", "מה הטלפון של המזכירות?"])
def test_not_explicit(text):
    assert not is_explicit_request(text)


def test_frustration():
    assert sentiment_score("זה ממש לא עוזר, נמאס!!!") >= 0.5
    assert is_frustrated("this is useless")
    assert not is_frustrated("תודה רבה, עזרת מאוד")
    assert is_frustrated("שוב אותה שאלה", repeats=2)


def test_israeli_id_checksum():
    assert valid_israeli_id("000000018")
    assert not valid_israeli_id("123456789")


def test_contact_validation():
    with pytest.raises(ValueError):
        ContactDetails(email="not-an-email")
    c = ContactDetails(name="Dana", phone="050-1234567")
    assert c.check_required(["name", "phone", "email"]) == []  # phone OR email is enough
    assert ContactDetails(name="Dana").check_required(["name", "phone", "email"]) == ["phone", "email"]


def test_routing_by_topic(site):
    assert route(site, "אני רוצה פריסת תשלומים של שכר הלימוד").id == "tuition"
    assert route(site, "רציתי לערער על ציון בבחינה").id == "student-office"
    assert route(site, "משהו כללי בלי נושא ברור").id == site.handoff.default_department


def test_contact_card_links(site):
    card = build_contact_card(site.department("tuition"), "he")
    assert card["links"]["waze"].startswith("https://waze.com/ul?q=")
    assert "travelmode=transit" in card["links"]["transit"]
    assert card["links"]["call"].startswith("tel:")
