import yaml

with open('config.yaml', 'r', encoding='utf-8') as f:
    config = yaml.safe_load(f)

stable_symbols = ['USDC', 'FDUSD', 'EUR', 'USD1', 'TUSD', 'BUSD', 'USDP', 'PAXG', 'DAI', 'AEUR', 'NGN', 'BRL', 'TRY', 'RUB']

filtered = []
for s in config['exchange']['symbols']:
    if not any(st in s for st in stable_symbols):
        filtered.append(s)

print(f"Removed {len(config['exchange']['symbols']) - len(filtered)} stable symbols.")
config['exchange']['symbols'] = filtered

with open('config.yaml', 'w', encoding='utf-8') as f:
    yaml.dump(config, f, allow_unicode=True, default_flow_style=False)
