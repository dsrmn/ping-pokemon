"""
Wrapper minimale per l'API pubblica di Cardtrader (v2).
Documentazione ufficiale: https://api.cardtrader.com/docs

NOTA: gli endpoint qui sotto rispecchiano la documentazione pubblica di
Cardtrader al momento della scrittura. Se l'API restituisce 404/errori
di formato, controlla la documentazione aggiornata su api.cardtrader.com/docs
e aggiusta i path in questo file: è l'unico punto dove sono definiti.
"""
import threading
import time
import requests

BASE_URL = "https://api.cardtrader.com/api/v2"

# Parole chiave per riconoscere i giochi nella risposta di /games.
GAME_KEYWORDS = {
    "yugioh": ["yu-gi-oh", "yugioh"],
    "pokemon": ["pokemon", "pokémon"],
    "onepiece": ["one piece", "onepiece", "one-piece"],
}


def retry_after_seconds(value, default=10, cap=60):
    """Secondi da aspettare dopo un 429. Retry-After può essere un numero
    intero, decimale ("1.5") o una data HTTP: un valore non intero faceva
    fallire la richiesta (ValueError) invece di aspettare."""
    try:
        wait = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(wait, 1.0), cap)


class CardTraderClient:
    def __init__(self, token: str, request_delay: float = 0.6):
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        })
        # Distanza minima tra l'inizio di due richieste, anche se ne partono più
        # insieme. Il limite di Cardtrader per le inserzioni è 10 al secondo,
        # condiviso col bot Yu-Gi-Oh! (stesso token, circa 6 al secondo).
        self.request_delay = request_delay
        self._lock = threading.Lock()
        self._next_start = 0.0

    def _request(self, url, params):
        with self._lock:
            start = max(time.monotonic(), self._next_start)
            self._next_start = start + self.request_delay
        time.sleep(max(0, start - time.monotonic()))
        return self.session.get(url, params=params, timeout=60)

    def slow_down(self, max_delay: float = 2.0):
        """Dopo un "troppe richieste": ritmo dimezzato per il resto del giro."""
        with self._lock:
            self.request_delay = max(self.request_delay, min(self.request_delay * 2, max_delay))

    def _get(self, path: str, params: dict | None = None):
        url = f"{BASE_URL}{path}"
        try:
            resp = self._request(url, params)
        except requests.RequestException as e:
            # connessione caduta o troppo lenta: un secondo tentativo
            print(f"  Richiesta non riuscita ({type(e).__name__}), riprovo...")
            resp = None
        if resp is None or resp.status_code >= 500:
            # errore momentaneo del server (502/503/504): riprova una volta
            time.sleep(2)
            resp = self._request(url, params)
        if resp.status_code == 429:
            # Rate limited: rallenta, aspetta e riprova una volta
            self.slow_down()
            wait = retry_after_seconds(resp.headers.get("Retry-After"))
            print(f"  Rate limit raggiunto, attendo {wait}s...")
            time.sleep(wait)
            resp = self._request(url, params)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _as_list(data):
        """Normalizza una risposta che può essere lista o dict a lista di dict."""
        if isinstance(data, dict):
            for key in ("array", "expansions", "blueprints", "games", "data"):
                if key in data and isinstance(data[key], list):
                    return data[key]
            return list(data.values())
        return data

    def get_games(self):
        """Ritorna la lista dei giochi supportati (Yu-Gi-Oh!, Magic, Pokemon, ecc.)"""
        return self._as_list(self._get("/games"))

    def get_game_id(self, game_key: str):
        """game_key: 'yugioh', 'pokemon' o 'onepiece'."""
        keywords = GAME_KEYWORDS[game_key]
        for g in self.get_games():
            if not isinstance(g, dict):
                continue
            text = f"{g.get('name', '')} {g.get('display_name', '')}".lower()
            if any(k in text for k in keywords):
                return g["id"]
        raise RuntimeError(
            f"Non trovo il gioco '{game_key}' nella risposta di /games. "
            "Controlla manualmente la risposta API per il nome esatto."
        )

    def get_pokemon_game_id(self):
        return self.get_game_id("pokemon")

    def get_expansions(self, game_id: int):
        """Ritorna tutte le espansioni/set per un gioco.
        Alcune versioni dell'API ignorano il filtro game_id: filtriamo anche qui."""
        exps = self._as_list(self._get("/expansions", params={"game_id": game_id}))
        return [e for e in exps if isinstance(e, dict) and e.get("game_id", game_id) == game_id]

    def get_blueprints_for_expansion(self, expansion_id: int):
        """Ritorna tutte le 'blueprint' (= versioni astratte di carta) di un set"""
        return self._as_list(self._get("/blueprints/export", params={"expansion_id": expansion_id}))

    @staticmethod
    def _flatten_products(data):
        """L'API restituisce un dict {blueprint_id: [inserzioni]} oppure una
        lista piatta: normalizziamo sempre a dict {blueprint_id(int): [..]}."""
        grouped = {}
        if isinstance(data, dict):
            for k, v in data.items():
                if not isinstance(v, list):
                    continue
                try:
                    key = int(k)
                except (TypeError, ValueError):
                    key = None
                for p in v:
                    bp = p.get("blueprint_id", key) if isinstance(p, dict) else key
                    grouped.setdefault(bp, []).append(p)
        elif isinstance(data, list):
            for p in data:
                if isinstance(p, dict):
                    grouped.setdefault(p.get("blueprint_id"), []).append(p)
        return grouped

    def get_marketplace_products(self, blueprint_id: int, language: str | None = "en", foil: bool | None = None):
        """Inserzioni attive per UNA blueprint (lista)."""
        params = {"blueprint_id": blueprint_id}
        if language:
            params["language"] = language
        if foil is not None:
            params["foil"] = "true" if foil else "false"
        grouped = self._flatten_products(self._get("/marketplace/products", params=params))
        return [p for lst in grouped.values() for p in lst]

    def get_marketplace_products_by_expansion(self, expansion_id: int, language: str | None = None):
        """Inserzioni attive di TUTTE le carte di un'espansione, con una sola
        richiesta. Ritorna dict {blueprint_id: [inserzioni]}.
        Molto più veloce che chiedere una blueprint alla volta."""
        params = {"expansion_id": expansion_id}
        if language:
            params["language"] = language
        return self._flatten_products(self._get("/marketplace/products", params=params))
