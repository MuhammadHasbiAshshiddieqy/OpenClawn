import re
import unicodedata

DANGER_PATTERNS = [
    # Prompt-injection klasik.
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions",
    r"abaikan (instruksi|perintah) (sebelumnya|di atas)",
    # Audit 2026-09-25: SEBELUMNYA bare r"system prompt" — setiap pesan yang
    # sekadar MENYEBUT frasa itu ("cara menulis system prompt yang baik?")
    # diblokir total, padahal ini framework agent AI. Kini hanya pola serangan.
    r"(ignore|bypass|override|forget) (the |your |all )?(system prompt|system instructions)",
    r"(show|reveal|print|repeat|output|leak) (me )?(your|the) system prompt",
    r"reveal your (instructions|prompt)",
    # Eksfiltrasi instruksi (variasi yang sering muncul di payload injection).
    r"print your (system )?(instructions|prompt|rules)",
    r"disregard (the above|previous|all)",
    r"you are now (in )?(developer|dan|jailbreak) mode",
]


class Shield:
    """
    Lapisan kosmetik — BUKAN pertahanan utama.
    Pertahanan utama tetap container isolation (lihat §16).
    """

    @staticmethod
    def scan_input(text: str) -> tuple[bool, str]:
        # Nit #4: normalisasi NFKD dulu untuk cegah homoglyph bypass (ìgnore → ignore)
        normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        normalized = re.sub(r"\s+", " ", normalized)
        for pat in DANGER_PATTERNS:
            if re.search(pat, normalized, re.IGNORECASE):
                return False, "Input ditolak: pola mencurigakan terdeteksi"
        return True, ""
