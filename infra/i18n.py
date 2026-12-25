"""UI locale (bahasa tampilan web) — default English, opsional Indonesian.

Terpisah dari locale AGENT (§1.5, respons agent selalu mengikuti bahasa user
apa adanya — TIDAK diubah oleh modul ini). Ini murni untuk teks STATIS di
web/templates/*.html: label nav, tombol, judul halaman, pesan status.

Kamus string dipisahkan ke `infra/i18n_en.py` dan `infra/i18n_id.py` (Wave 10);
`STRINGS` tetap dibangun ulang di sini untuk kompatibilitas 100%.
"""

from infra.i18n_en import EN_STRINGS
from infra.i18n_id import ID_STRINGS

DEFAULT_LOCALE = "en"
LOCALES = ("en", "id")

STRINGS: dict[str, dict[str, str]] = {
    k: {"en": EN_STRINGS[k], "id": ID_STRINGS.get(k, "")}
    for k in dict.fromkeys((*EN_STRINGS.keys(), *ID_STRINGS.keys()))
    if k in EN_STRINGS
}
for _extra_key in ID_STRINGS:
    if _extra_key not in STRINGS:
        STRINGS[_extra_key] = {"en": "", "id": ID_STRINGS[_extra_key]}


def t(key: str, locale: str, **kwargs: str) -> str:
    """Terjemahkan `key` ke `locale`. Key hilang / locale tak dikenal → fallback English.

    `kwargs` di-format ke string via `str.format` (mis. `t('metrics.of', locale, n=5)`).
    Fail-safe: key tak ada di STRINGS → kembalikan key itu sendiri (kelihatan di UI,
    gampang dilacak) alih-alih melempar exception dan mematikan seluruh halaman.
    """
    entry = STRINGS.get(key)
    if not entry:
        return key
    text = entry.get(locale) or entry.get(DEFAULT_LOCALE) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, IndexError):
            return text
    return text


def translator(locale: str):
    """Buat closure `t(key, **kwargs)` dengan locale sudah terikat — dipakai di Jinja2 context."""
    normalized = locale if locale in LOCALES else DEFAULT_LOCALE

    def _t(key: str, **kwargs: str) -> str:
        return t(key, normalized, **kwargs)

    return _t
