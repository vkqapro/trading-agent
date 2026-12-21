"""Small OKX REST client for public candles and future private order work."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import pandas as pd
import requests

from src.crypto.config import CRYPTO_SETTINGS

# User-selected operating boundary: both market data and orders use IBKR only.
IBKR_ONLY_CRYPTO = True

OKX_BAR_BY_TIMEFRAME = {
    # Use UTC-anchored daily candles so the active 24/7 crypto day displays
    # as today's date in the dashboard. OKX's plain "1D" candle is anchored
    # to UTC+8, which appears as the previous UTC/US calendar date.
    "daily": "1Dutc",
    "intraday_4h": "4H",
    "intraday_1h": "1H",
    "intraday_5m": "5m",
}


@dataclass(frozen=True)
class OKXInstrument:
    inst_id: str
    inst_type: str
    base_ccy: str = ""
    quote_ccy: str = ""
    state: str = ""
    lot_sz: str = ""
    min_sz: str = ""
    tick_sz: str = ""


class OKXClient:
    def __init__(self, base_url: str | None = None, timeout: int | None = None) -> None:
        self.base_url = (base_url or CRYPTO_SETTINGS.okx_base_url).rstrip("/")
        self.timeout = timeout or CRYPTO_SETTINGS.request_timeout_seconds

    def _request(self, method: str, path: str, *, params: Optional[dict] = None, body: Optional[dict] = None, private: bool = False) -> Dict[str, Any]:
        if IBKR_ONLY_CRYPTO:
            raise RuntimeError("IBKR-only mode: OKX market data and execution are disabled")
        url = f"{self.base_url}{path}"
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        payload = json.dumps(body or {}, separators=(",", ":")) if body else ""
        sign_path = path
        if params:
            sign_path = f"{path}?{urlencode(params)}"
        if private:
            headers.update(self._auth_headers(method, sign_path, payload))
        response = requests.request(method, url, params=params, data=payload or None, headers=headers, timeout=self.timeout)
        try:
            data = response.json()
        except ValueError:
            data = {"code": str(response.status_code), "msg": response.text[:300]}
        if response.status_code >= 400:
            raise RuntimeError(
                f"OKX HTTP {response.status_code} code={data.get('code')} msg={data.get('msg')}"
            )
        if str(data.get("code", "0")) != "0":
            details = data.get("data")
            if isinstance(details, list) and details:
                rendered = "; ".join(
                    f"sCode={row.get('sCode')} sMsg={row.get('sMsg')}"
                    for row in details
                    if isinstance(row, dict)
                )
                if rendered:
                    raise RuntimeError(f"OKX error code={data.get('code')} msg={data.get('msg')} details={rendered}")
            raise RuntimeError(f"OKX error code={data.get('code')} msg={data.get('msg')}")
        return data

    def _auth_headers(self, method: str, path: str, body: str) -> Dict[str, str]:
        if not (CRYPTO_SETTINGS.okx_api_key and CRYPTO_SETTINGS.okx_api_secret and CRYPTO_SETTINGS.okx_api_passphrase):
            raise RuntimeError("OKX private credentials are not configured.")
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        prehash = f"{timestamp}{method.upper()}{path}{body}"
        digest = hmac.new(CRYPTO_SETTINGS.okx_api_secret.encode(), prehash.encode(), hashlib.sha256).digest()
        return {
            "OK-ACCESS-KEY": CRYPTO_SETTINGS.okx_api_key,
            "OK-ACCESS-SIGN": base64.b64encode(digest).decode(),
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": CRYPTO_SETTINGS.okx_api_passphrase,
            "x-simulated-trading": "1" if CRYPTO_SETTINGS.okx_simulated_trading else "0",
        }

    def instruments(self, inst_type: str = "SPOT") -> List[OKXInstrument]:
        data = self._request("GET", "/api/v5/public/instruments", params={"instType": inst_type.upper()})
        rows = data.get("data", [])
        return [
            OKXInstrument(
                inst_id=str(row.get("instId", "")),
                inst_type=str(row.get("instType", inst_type)).upper(),
                base_ccy=str(row.get("baseCcy", "")),
                quote_ccy=str(row.get("quoteCcy", "")),
                state=str(row.get("state", "")),
                lot_sz=str(row.get("lotSz", "")),
                min_sz=str(row.get("minSz", "")),
                tick_sz=str(row.get("tickSz", "")),
            )
            for row in rows
            if isinstance(row, dict) and row.get("instId")
        ]

    def account_instruments(self, inst_type: str = "SPOT") -> List[OKXInstrument]:
        """Return instruments enabled for the authenticated OKX account.

        This is intentionally separate from :meth:`instruments`: the public
        catalog can contain symbols that the connected Demo account cannot
        trade. The endpoint is read-only and uses the configured simulated
        trading header when Demo mode is enabled.
        """
        data = self._request(
            "GET",
            "/api/v5/account/instruments",
            params={"instType": inst_type.upper()},
            private=True,
        )
        rows = data.get("data", [])
        return [
            OKXInstrument(
                inst_id=str(row.get("instId", "")),
                inst_type=str(row.get("instType", inst_type)).upper(),
                base_ccy=str(row.get("baseCcy", "")),
                quote_ccy=str(row.get("quoteCcy", "")),
                state=str(row.get("state", "")),
                lot_sz=str(row.get("lotSz", "")),
                min_sz=str(row.get("minSz", "")),
                tick_sz=str(row.get("tickSz", "")),
            )
            for row in rows
            if isinstance(row, dict) and row.get("instId")
        ]

    def candles(self, inst_id: str, timeframe: str, limit: int | None = None) -> pd.DataFrame:
        bar = OKX_BAR_BY_TIMEFRAME.get(timeframe, timeframe)
        data = self._request(
            "GET",
            "/api/v5/market/candles",
            params={"instId": inst_id, "bar": bar, "limit": str(limit or CRYPTO_SETTINGS.candle_limit)},
        )
        rows = data.get("data", [])
        parsed = []
        # OKX: [ts,o,h,l,c,vol,volCcy,volCcyQuote,confirm]
        for row in rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            parsed.append({
                "date": pd.to_datetime(int(row[0]), unit="ms", utc=True),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
                "quote_volume": float(row[7]) if len(row) > 7 and row[7] not in (None, "") else None,
                "confirmed": str(row[8]) == "1" if len(row) > 8 else True,
            })
        if not parsed:
            return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "quote_volume", "confirmed"])
        return pd.DataFrame(parsed).sort_values("date").reset_index(drop=True)

    def place_market_order(
        self,
        *,
        inst_id: str,
        side: str,
        size: str | float,
        td_mode: str = "cash",
        tgt_ccy: str | None = None,
        client_order_id: str | None = None,
        reduce_only: bool = False,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "instId": inst_id,
            "tdMode": td_mode,
            "side": side.lower(),
            "ordType": "market",
            "sz": str(size),
        }
        if tgt_ccy:
            body["tgtCcy"] = tgt_ccy
        if client_order_id:
            body["clOrdId"] = client_order_id[:32]
        if reduce_only:
            body["reduceOnly"] = "true"
        return self._request("POST", "/api/v5/trade/order", body=body, private=True)

    def place_spot_order(
        self,
        *,
        inst_id: str,
        side: str,
        size: str | float,
        order_type: str,
        price: str | float | None = None,
        client_order_id: str | None = None,
        stop: str | float | None = None,
        target: str | float | None = None,
        attached_algo_client_order_id: str | None = None,
    ) -> Dict[str, Any]:
        """Place a SPOT order, optionally with attached market-exit TP/SL.

        Private requests always inherit the configured OKX demo header from
        :meth:`_auth_headers`. Callers must still enforce demo-only policy
        before invoking this method so a configuration error fails closed.
        """
        normalized_type = str(order_type or "").strip().lower()
        if normalized_type not in {"market", "limit"}:
            raise ValueError("OKX SPOT order_type must be MARKET or LIMIT.")
        if normalized_type == "limit" and price is None:
            raise ValueError("OKX SPOT LIMIT orders require an entry price.")

        body: Dict[str, Any] = {
            "instId": inst_id,
            "tdMode": "cash",
            "side": side.lower(),
            "ordType": normalized_type,
            "sz": str(size),
        }
        if normalized_type == "market":
            body["tgtCcy"] = "base_ccy"
        else:
            body["px"] = str(price)
        if client_order_id:
            body["clOrdId"] = client_order_id[:32]

        if stop is not None or target is not None:
            attached: Dict[str, Any] = {}
            if attached_algo_client_order_id:
                attached["attachAlgoClOrdId"] = attached_algo_client_order_id[:32]
            if target is not None:
                attached.update({
                    "tpTriggerPx": str(target),
                    "tpTriggerPxType": "last",
                    "tpOrdPx": "-1",
                })
            if stop is not None:
                attached.update({
                    "slTriggerPx": str(stop),
                    "slTriggerPxType": "last",
                    "slOrdPx": "-1",
                })
            body["attachAlgoOrds"] = [attached]

        return self._request("POST", "/api/v5/trade/order", body=body, private=True)

    def order_details(self, *, inst_id: str, order_id: str | None = None, client_order_id: str | None = None) -> Dict[str, Any]:
        if bool(order_id) == bool(client_order_id):
            raise ValueError("Provide exactly one order ID or client order ID")
        params = {"instId": inst_id}
        params["ordId" if order_id else "clOrdId"] = str(order_id or client_order_id)
        return self._request(
            "GET",
            "/api/v5/trade/order",
            params=params,
            private=True,
        )
