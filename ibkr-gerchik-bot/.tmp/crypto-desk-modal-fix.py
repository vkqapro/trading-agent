from pathlib import Path

path = Path('dashboard_react/index.html')
text = path.read_text(encoding='utf-8')
old = "{orderConfirm.status==='HUMAN_REVIEWED_BLOCKED'?`MANUAL LIFECYCLE OVERRIDE"
new = "{crypto?'OKX Demo SPOT only · submits after your confirmation · uncertain results require reconciliation':orderConfirm.status==='HUMAN_REVIEWED_BLOCKED'?`MANUAL LIFECYCLE OVERRIDE"
assert text.count(old) == 1
text = text.replace(old, new)
text = text.replace("['Shares',orderConfirm.quantity]", "[crypto?'Units':'Shares',orderConfirm.quantity]")
path.write_text(text, encoding='utf-8')
