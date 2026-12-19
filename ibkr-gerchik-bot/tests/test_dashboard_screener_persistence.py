from pathlib import Path


INDEX_HTML = Path(__file__).parents[1] / "dashboard_react" / "index.html"


def test_stock_screener_remains_mounted_across_tab_switches() -> None:
    html = INDEX_HTML.read_text(encoding="utf-8")

    persistent = '<div style={{display:tab===\'screener\'?\'block\':\'none\'}} aria-hidden={tab!==\'screener\'}>'
    assert persistent in html
    assert '<ErrBound key="persistent-stock-screener">' in html
    assert '<TabMarketScreener refreshKey={refreshKey} asset="stock"/>' in html
    assert "{tab==='screener'  && <TabMarketScreener" not in html
