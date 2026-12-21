from pathlib import Path

path = Path('dashboard_react/index.html')
text = path.read_text(encoding='utf-8')
old = 'const readyTransitionCheck = proposal => { const source='
new = 'const readyTransitionCheck = proposal => { if(proposal?.ready_check) return proposal.ready_check; const source='
assert text.count(old) == 1
path.write_text(text.replace(old, new), encoding='utf-8')
