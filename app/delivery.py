import re
import unicodedata


def normalize_delivery_city(value):
    city = re.sub(r"\s+", " ", str(value or "").strip())
    if not city or len(city) > 100:
        return None, None
    ascii_city = unicodedata.normalize("NFKD", city).encode("ascii", "ignore").decode("ascii")
    city_key = re.sub(r"[^a-z0-9 ]", "", ascii_city.casefold())
    city_key = re.sub(r"\s+", " ", city_key).strip()
    if not city_key:
        return None, None
    return city, city_key


def normalize_delivery_state(value):
    state = str(value or "").strip().upper()
    return state if re.fullmatch(r"[A-Z]{2}", state) else None
