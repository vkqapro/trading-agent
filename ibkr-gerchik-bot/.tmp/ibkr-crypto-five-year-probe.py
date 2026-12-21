from src.brokers.ibkr import IBKRClient, Crypto

broker = IBKRClient()
try:
    broker.ib.connect(host=broker.config.host, port=broker.config.port, clientId=19006, timeout=8, readonly=True)
    broker._attach_error_handler()
    for symbol in ("ETH", "BTC"):
        found = broker.discover_crypto_contracts([symbol])
        matches = [c for c in found if c.get("provider") == "PAXOS" and c.get("currency") == "USD"]
        if not matches:
            print(f"{symbol}: no PAXOS USD contract", flush=True)
            continue
        contract = Crypto(symbol, "PAXOS", "USD")
        contract.conId = int(matches[0]["conId"])
        bars = broker.ib.reqHistoricalData(contract, endDateTime="", durationStr="5 Y", barSizeSetting="1 day", whatToShow="AGGTRADES", useRTH=False, formatDate=1, timeout=90)
        print(f"{symbol}: count={len(bars)} first={bars[0].date if bars else None} last={bars[-1].date if bars else None}", flush=True)
        print(f"{symbol}: last_10_dates={[str(b.date) for b in bars[-10:]]}", flush=True)
finally:
    broker.disconnect()
