from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.brokers.ibkr import IBKRClient


class ShareClassAliasTests(unittest.TestCase):
    def test_local_bfb_symbol_qualifies_as_ibkr_bf_space_b(self) -> None:
        recorded = []

        def qualify(contract):
            recorded.append(contract.symbol)
            contract.conId = 4931
            return [contract]

        broker = IBKRClient.__new__(IBKRClient)
        broker.ib = SimpleNamespace(qualifyContracts=qualify)
        contract = broker.create_stock_contract('BFB')

        self.assertEqual(recorded, ['BF B'])
        self.assertEqual(contract.conId, 4931)

    def test_bfb_alias_rejects_wrong_contract_id(self) -> None:
        def qualify(contract):
            contract.conId = 999
            return [contract]

        broker = IBKRClient.__new__(IBKRClient)
        broker.ib = SimpleNamespace(qualifyContracts=qualify)
        with self.assertRaisesRegex(ValueError, 'BFB'):
            broker.create_stock_contract('BFB')


if __name__ == '__main__':
    unittest.main()
