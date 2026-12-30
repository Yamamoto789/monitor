from datetime import date, timedelta
from unittest import TestCase

from scripts.build_series import parse, validate

DAY = date(2026, 12, 28)
HEADER = "Cboe Symbol,OSI Symbol,Underlying,Matching Unit,Closing Only"
CALL = 'abc,SPXW  261228C07000125,"SPX",33,False'
PUT = CALL.replace("C070", "P070")


class C1DirectoryTests(TestCase):
    def test_strips_non_subscription_fields_and_expired_contracts(self):
        data = parse(
            [
                HEADER,
                CALL,
                PUT,
                CALL.replace("261228", "261224"),
                'abc,ABC,"ABC",2,False',
            ],
            DAY,
        )
        self.assertEqual(
            data,
            {"date": "2026-12-28", "count": 2, "series": {"SPXW261228": [7000125]}},
        )

    def test_missing_duplicate_or_invalid_side(self):
        for lines in ([CALL], [CALL, PUT, CALL], [CALL, PUT.replace("P070", "A070")]):
            with self.assertRaises(ValueError):
                parse([HEADER, *lines], DAY)

    def test_reject_bad_coverage_stale_and_future(self):
        groups = {f"SPXW2701{i:02}": list(range(1, 201)) for i in range(1, 31)}
        data = {"date": str(DAY), "count": 12000, "series": groups}
        with self.assertRaises(ValueError):
            validate(data, DAY)
        groups["SPX270115"] = groups.pop("SPXW270115")
        self.assertEqual(validate(data, DAY), data)
        for diff in (-1, 7):
            with self.assertRaises(ValueError):
                validate(data, DAY + timedelta(days=diff))
        with self.assertRaises(ValueError):
            validate(dict(data, count=12002), DAY)
