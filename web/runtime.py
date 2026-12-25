"""Runtime lookup helper untuk router modular agar tetap kompatibel dengan
`importlib.reload(web.main)` dan monkeypatching atribut `web.main.*` di test.
"""

import sys


def get_main():
    return sys.modules["web.main"]
