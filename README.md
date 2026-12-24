# DistriSuite

DistriSuite compares a supplier invoice with deliveries and tracks sellable and held stock. It replays receipts, delivery closure, sales and inspected customer returns in order. Billing alone creates no stock.

The replay validates quantities, rejects excess receipts and sales, and limits returns to units sold. Identical retries count once within a replay. Reusing an event ID with different data raises an error.

## Run locally

Use uv and Python 3.12 from the project root. The application uses only the Python standard library. Ruff is the sole development dependency, locked in `uv.lock`.

```sh
uv lock --check
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python build_demo.py
```

Open `dist/index.html` in a browser. Use the event buttons or arrow keys to compare snapshots. To print the same balances in the terminal, run `uv run --locked python -m distri.sample`.

## Synthetic demo

Orchard Wholesale’s fictional invoice INV-104 covers 120 units of S12 bar soap at $2.50 each, for a total of **$300.00 USD**. Pick **Delivery 2**, then **Closure**. Both show 156 units on site. Closure confirms the four missing units. Select **Return** to see 89 units on site.

| Record | What happened | Sellable | Held |
| --- | --- | ---: | ---: |
| INV-104 | 120 billed, 40 already in stock | 40 | 0 |
| GR-1 | 72 received, 3 damaged | 109 | 3 |
| GR-2 | 44 received, 1 damaged | 152 | 4 |
| CL-1 | Supplier confirms the delivery is complete | 152 | 4 |
| SO-1 | 70 sold | 82 | 4 |
| RT-1 | 3 returned, 1 held | 84 | 5 |

After explicit closure, the supplier review counts four units damaged on arrival and four confirmed missing. The provisional discrepancy is **$20.00** (8 × $2.50). The discrepancy rate is **6.67%** (8 ÷ 120 billed units, rounded to two decimal places). Sales and customer returns affect warehouse stock only. No credit has been issued.

`distri/sample.py` defines the currency and unit price. Money uses Python’s `Decimal`. Inventory calculations use unit counts only.

## Limitations

The replay covers one SKU and one invoice line in memory. Returns use total sales for the case. Duplicate protection ends with each replay. A live system would need sale-line links, permissions and transaction controls.

The offline report uses fixed synthetic events. It has no database, sign-in, uploads, model calls or purchasing actions. Keep customer records and credentials outside the project. Use placeholders only in `.env.example`.
