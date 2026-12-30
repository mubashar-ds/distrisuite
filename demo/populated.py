"""Synthetic trade documents submitted through the signed local ASGI application."""

from secrets import token_hex

import httpx

from demo.server import ORIGIN, create_demo

# Four products per supplier. SKU, description, unit, carton size, buying and selling PKR.
PRODUCTS = [
    ("00001", "Spring water · 500 ml", "bottle", 12, "50.25", "65"),
    ("C02", "Lime soda · 250 ml", "can", 24, "80", "105"),
    ("J03", "Mango nectar · 1 L", "box", 12, "240", "275"),
    ("T04", "Iced tea · 350 ml", "bottle", 12, "95", "120"),
    ("S12", "Bar soap · 120 g", "bar", 24, "90", "115"),
    ("H06", "Hand wash · 250 ml", "bottle", 12, "210", "260"),
    ("L07", "Laundry powder · 1 kg", "bag", 6, "420", "485"),
    ("D08", "Dish liquid · 750 ml", "bottle", 6, "325", "370"),
    ("R09", "Basmati rice · 1 kg", "bag", 12, "310", "365"),
    ("B10", "Oat biscuits · 90 g", "pack", 24, "70", "85"),
    ("O11", "Sunflower oil · 1 L", "bottle", 12, "525", "590"),
    ("F12", "Chickpea flour · 500 g", "bag", 12, "145", "175"),
]


def expand(data):
    data["suppliers"].append({"supplier": "S3", "name": "Valley Pantry Supply"})
    data["skus"] = [
        {"sku": sku, "product_name": name, "base_unit": unit}
        for sku, name, unit, *_ in PRODUCTS
    ]
    data["packaging"] = [
        {"sku": sku, "pack": pack, "factor": size}
        for sku, _, _, factor, *_ in PRODUCTS
        for pack, size in [("each", 1), ("carton", factor)]
    ]


def documents():
    for warehouse in ("A", "B"):
        for index in range(3):
            supplier = f"S{index + 1}"
            ref = f"{warehouse}-{supplier}"
            invoice = "PO-" + ref
            path = "/purchase-invoices/" + invoice
            ordered, delivered = [], []
            for line, (sku, _, _, factor, cost, _) in enumerate(
                PRODUCTS[index * 4 : index * 4 + 4], 1
            ):
                pack = {"sku": sku, "pack": "carton", "factor": factor}
                ordered.append(dict(**pack, packs=40, unit_price=cost))
                short, damage = (0, 0)
                if line == 1:
                    short, damage = {
                        "A-S1": (2, 5),
                        "B-S1": (0, 3),
                        "A-S2": (10, 0),
                        "B-S2": (1, 4),
                    }.get(ref, (0, 0))
                delivered.append(
                    dict(
                        **pack,
                        invoice_line_no=line,
                        packs=40 - short,
                        damaged=str(damage),
                    )
                )
            yield (
                "/purchase-invoices",
                {
                    "invoice_ref": invoice,
                    "supplier": supplier,
                    "currency": "PKR",
                    "lines": ordered,
                },
            )
            yield (
                path + "/receipts",
                {
                    "receipt_ref": "GR-" + ref,
                    "warehouse": warehouse,
                    "lines": delivered,
                },
            )
            if ref != "A-S2":
                yield path + "/closure", {}
        # Eight mixed retail orders, twelve cartons per product across all orders.
        quantities = (1, 2, 1, 3, 2, 1, 1, 1)
        for order in range(8):
            lines = [
                {
                    "sku": sku,
                    "pack": "carton",
                    "factor": factor,
                    "packs": quantities[(order + i) % 8],
                    "unit_price": price,
                }
                for i, (sku, _, _, factor, _, price) in enumerate(PRODUCTS)
            ]
            yield (
                "/sales",
                {
                    "sale_ref": f"SO-{warehouse}-{order + 1:02}",
                    "warehouse": warehouse,
                    "currency": "PKR",
                    "lines": lines,
                },
            )
    for ref, sale, line, units, damage in [
        ("RT-A-01", "A-01", 1, 10, 2),
        ("RT-A-02", "A-02", 5, 3, 0),
        ("RT-B-01", "B-01", 3, 6, 1),
    ]:
        yield (
            f"/sales/SO-{sale}/returns",
            {
                "return_ref": ref,
                "line_no": line,
                "returned_units": str(units),
                "damaged_units": str(damage),
            },
        )


async def populate(business):
    code = token_hex(24)
    app = create_demo(business, code, populated=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, trust_env=False
        ) as client,
    ):
        auth = await client.post(
            "/session", json={"code": code}, headers={"Origin": ORIGIN}
        )
        client.headers["Authorization"] = (
            "Bearer " + auth.raise_for_status().json()["token"]
        )
        for i, (path, body) in enumerate(documents(), 1):
            result = await client.post(
                f"/api/v1/businesses/{business.business_id}" + path,
                headers={"Idempotency-Key": f"seed-{i}"},
                json=body,
            )
            if result.status_code != 201:
                raise RuntimeError(f"Sample document {i} failed ({result.status_code})")
