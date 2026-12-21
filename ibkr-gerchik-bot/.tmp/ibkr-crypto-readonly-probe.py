from src.brokers.ibkr import IBKRClient

broker = IBKRClient()
try:
    broker.ib.connect(host=broker.config.host, port=broker.config.port, clientId=19001,
                      timeout=8, readonly=True)
    broker._attach_error_handler()
    contracts = broker.discover_crypto_contracts(["BTC", "ETH"])
    print("discovered", [(c["symbol"], c["provider"], c["currency"]) for c in contracts], flush=True)
    if contracts:
        bars = broker.get_crypto_historical_bars(contracts[0], "1D")
        print("bars", contracts[0]["symbol"], 0 if bars is None else len(bars), flush=True)
        if bars is not None and not bars.empty:
            print("bar_columns", list(bars.columns), "latest_date", str(bars.iloc[-1]["date"]),
                  "volume", str(bars.iloc[-1].get("volume")), flush=True)
finally:
    broker.disconnect()
