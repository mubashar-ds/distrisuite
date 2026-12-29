"""Create append-only business facts, projections and posting guards.

Revision ID: b001
Revises: None
"""

from alembic import op

revision: str = "b001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE distri.business (
            business_id UUID NOT NULL,
            name VARCHAR NOT NULL,
            time_zone VARCHAR NOT NULL,
            currency VARCHAR(3) NOT NULL,
            CONSTRAINT pk_business PRIMARY KEY (business_id),
            CONSTRAINT ck_business_name_present CHECK (btrim(name) <> ''),
            CONSTRAINT ck_business_time_zone_present CHECK (btrim(time_zone) <> ''),
            CONSTRAINT ck_business_currency_code CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$')
        )
    """)

    op.execute("""
        CREATE TABLE distri.sku (
            business_id UUID NOT NULL,
            sku VARCHAR(80) NOT NULL,
            product_name VARCHAR NOT NULL,
            base_unit VARCHAR(80) NOT NULL,
            CONSTRAINT pk_sku PRIMARY KEY (business_id, sku),
            CONSTRAINT ck_sku_sku_present CHECK (btrim(sku) <> ''),
            CONSTRAINT ck_sku_product_name_present CHECK (btrim(product_name) <> ''),
            CONSTRAINT ck_sku_base_unit_present CHECK (btrim(base_unit) <> ''),
            CONSTRAINT fk_sku_business_id_business
                FOREIGN KEY(business_id)
                REFERENCES distri.business (business_id)
        )
    """)

    op.execute("""
        CREATE TABLE distri.supplier (
            business_id UUID NOT NULL,
            supplier VARCHAR(80) NOT NULL,
            name VARCHAR NOT NULL,
            CONSTRAINT pk_supplier PRIMARY KEY (business_id, supplier),
            CONSTRAINT ck_supplier_supplier_present CHECK (btrim(supplier) <> ''),
            CONSTRAINT ck_supplier_name_present CHECK (btrim(name) <> ''),
            CONSTRAINT fk_supplier_business_id_business
                FOREIGN KEY(business_id)
                REFERENCES distri.business (business_id)
        )
    """)

    op.execute("""
        CREATE TABLE distri.warehouse (
            business_id UUID NOT NULL,
            warehouse VARCHAR(80) NOT NULL,
            name VARCHAR NOT NULL,
            CONSTRAINT pk_warehouse PRIMARY KEY (business_id, warehouse),
            CONSTRAINT ck_warehouse_warehouse_present CHECK (btrim(warehouse) <> ''),
            CONSTRAINT ck_warehouse_name_present CHECK (btrim(name) <> ''),
            CONSTRAINT fk_warehouse_business_id_business
                FOREIGN KEY(business_id)
                REFERENCES distri.business (business_id)
        )
    """)

    op.execute("""
        CREATE TABLE distri.opening_stock (
            business_id UUID NOT NULL,
            opening_ref VARCHAR(80) NOT NULL,
            warehouse VARCHAR(80) NOT NULL,
            sku VARCHAR(80) NOT NULL,
            units BIGINT NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            batch VARCHAR(80),
            expires_on DATE,
            CONSTRAINT pk_opening_stock PRIMARY KEY (business_id, opening_ref),
            CONSTRAINT uq_opening_stock_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_opening_stock_request_key
                CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_opening_stock_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_opening_stock_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT ck_opening_stock_opening_ref_present CHECK (btrim(opening_ref) <> ''),
            CONSTRAINT fk_opening_stock_business_id_warehouse_warehouse
                FOREIGN KEY(business_id, warehouse)
                REFERENCES distri.warehouse (business_id, warehouse),
            CONSTRAINT fk_opening_stock_business_id_sku_sku
                FOREIGN KEY(business_id, sku)
                REFERENCES distri.sku (business_id, sku),
            CONSTRAINT ck_opening_stock_positive_units CHECK (units > 0)
        )
    """)
    op.execute(
        "CREATE INDEX ix_opening_stock_business_id_warehouse_sku ON distri.opening_stock (business_id, warehouse, sku)"
    )

    op.execute("""
        CREATE TABLE distri.packaging (
            business_id UUID NOT NULL,
            sku VARCHAR(80) NOT NULL,
            pack VARCHAR(80) NOT NULL,
            factor INTEGER NOT NULL,
            CONSTRAINT pk_packaging PRIMARY KEY (business_id, sku, pack, factor),
            CONSTRAINT fk_packaging_business_id_sku_sku
                FOREIGN KEY(business_id, sku)
                REFERENCES distri.sku (business_id, sku),
            CONSTRAINT ck_packaging_pack_present CHECK (btrim(pack) <> ''),
            CONSTRAINT ck_packaging_valid_factor CHECK (factor > 0 AND (pack <> 'each' OR factor = 1))
        )
    """)

    op.execute("""
        CREATE TABLE distri.purchase_invoice (
            business_id UUID NOT NULL,
            invoice_ref VARCHAR(80) NOT NULL,
            supplier VARCHAR(80) NOT NULL,
            currency VARCHAR(3) NOT NULL,
            line_count INTEGER NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_purchase_invoice PRIMARY KEY (business_id, invoice_ref),
            CONSTRAINT uq_purchase_invoice_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_purchase_invoice_request_key
                CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_purchase_invoice_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_purchase_invoice_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT ck_purchase_invoice_line_count CHECK (line_count > 0),
            CONSTRAINT ck_purchase_invoice_invoice_ref_present CHECK (btrim(invoice_ref) <> ''),
            CONSTRAINT ck_purchase_invoice_currency_code CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
            CONSTRAINT fk_purchase_invoice_business_id_supplier_supplier
                FOREIGN KEY(business_id, supplier)
                REFERENCES distri.supplier (business_id, supplier)
        )
    """)
    op.execute(
        "CREATE INDEX ix_purchase_invoice_business_id_supplier ON distri.purchase_invoice (business_id, supplier)"
    )

    op.execute("""
        CREATE TABLE distri.sale (
            business_id UUID NOT NULL,
            sale_ref VARCHAR(80) NOT NULL,
            warehouse VARCHAR(80) NOT NULL,
            currency VARCHAR(3) NOT NULL,
            line_count INTEGER NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_sale PRIMARY KEY (business_id, sale_ref),
            CONSTRAINT uq_sale_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_sale_request_key CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_sale_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_sale_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT ck_sale_line_count CHECK (line_count > 0),
            CONSTRAINT ck_sale_sale_ref_present CHECK (btrim(sale_ref) <> ''),
            CONSTRAINT ck_sale_currency_code CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
            CONSTRAINT fk_sale_business_id_warehouse_warehouse
                FOREIGN KEY(business_id, warehouse)
                REFERENCES distri.warehouse (business_id, warehouse)
        )
    """)
    op.execute(
        "CREATE INDEX ix_sale_business_id_warehouse ON distri.sale (business_id, warehouse)"
    )

    op.execute("""
        CREATE TABLE distri.delivery_closure (
            business_id UUID NOT NULL,
            invoice_ref VARCHAR(80) NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_delivery_closure PRIMARY KEY (business_id, invoice_ref),
            CONSTRAINT uq_delivery_closure_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_delivery_closure_request_key
                CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_delivery_closure_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_delivery_closure_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT fk_delivery_closure_business_id_invoice_ref_purchase_invoice
                FOREIGN KEY(business_id, invoice_ref)
                REFERENCES distri.purchase_invoice (business_id, invoice_ref)
        )
    """)

    op.execute("""
        CREATE TABLE distri.invoice_line (
            business_id UUID NOT NULL,
            invoice_ref VARCHAR(80) NOT NULL,
            unit_price NUMERIC NOT NULL,
            sku VARCHAR(80) NOT NULL,
            pack VARCHAR(80) NOT NULL,
            factor INTEGER NOT NULL,
            packs INTEGER NOT NULL,
            units BIGINT GENERATED ALWAYS AS (CAST(packs AS bigint) * factor) STORED NOT NULL,
            line_no INTEGER NOT NULL,
            CONSTRAINT pk_invoice_line PRIMARY KEY (business_id, invoice_ref, line_no),
            CONSTRAINT fk_invoice_line_business_id_sku_pack_factor_packaging
                FOREIGN KEY(business_id, sku, pack, factor)
                REFERENCES distri.packaging (business_id, sku, pack, factor),
            CONSTRAINT ck_invoice_line_positive_line CHECK (line_no > 0 AND packs > 0),
            CONSTRAINT ck_invoice_line_base_price
                CHECK (unit_price >= 0 AND unit_price < 1000000000000 AND unit_price = trunc(unit_price, 4)),
            CONSTRAINT fk_invoice_line_business_id_invoice_ref_purchase_invoice
                FOREIGN KEY(business_id, invoice_ref)
                REFERENCES distri.purchase_invoice (business_id, invoice_ref),
            CONSTRAINT uq_invoice_line_business_id_invoice_ref_line_no_sku UNIQUE (business_id, invoice_ref, line_no, sku)
        )
    """)

    op.execute("""
        CREATE TABLE distri.receipt (
            business_id UUID NOT NULL,
            receipt_ref VARCHAR(80) NOT NULL,
            invoice_ref VARCHAR(80) NOT NULL,
            warehouse VARCHAR(80) NOT NULL,
            line_count INTEGER NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_receipt PRIMARY KEY (business_id, receipt_ref),
            CONSTRAINT uq_receipt_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_receipt_request_key
                CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_receipt_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_receipt_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT ck_receipt_line_count CHECK (line_count > 0),
            CONSTRAINT ck_receipt_receipt_ref_present CHECK (btrim(receipt_ref) <> ''),
            CONSTRAINT fk_receipt_business_id_invoice_ref_purchase_invoice
                FOREIGN KEY(business_id, invoice_ref)
                REFERENCES distri.purchase_invoice (business_id, invoice_ref),
            CONSTRAINT fk_receipt_business_id_warehouse_warehouse
                FOREIGN KEY(business_id, warehouse)
                REFERENCES distri.warehouse (business_id, warehouse),
            CONSTRAINT uq_receipt_business_id_receipt_ref_invoice_ref UNIQUE (business_id, receipt_ref, invoice_ref)
        )
    """)
    op.execute(
        "CREATE INDEX ix_receipt_business_id_invoice_ref ON distri.receipt (business_id, invoice_ref)"
    )

    op.execute("""
        CREATE TABLE distri.sale_line (
            business_id UUID NOT NULL,
            sale_ref VARCHAR(80) NOT NULL,
            unit_price NUMERIC NOT NULL,
            sku VARCHAR(80) NOT NULL,
            pack VARCHAR(80) NOT NULL,
            factor INTEGER NOT NULL,
            packs INTEGER NOT NULL,
            units BIGINT GENERATED ALWAYS AS (CAST(packs AS bigint) * factor) STORED NOT NULL,
            batch VARCHAR(80),
            expires_on DATE,
            line_no INTEGER NOT NULL,
            CONSTRAINT pk_sale_line PRIMARY KEY (business_id, sale_ref, line_no),
            CONSTRAINT fk_sale_line_business_id_sku_pack_factor_packaging
                FOREIGN KEY(business_id, sku, pack, factor)
                REFERENCES distri.packaging (business_id, sku, pack, factor),
            CONSTRAINT ck_sale_line_positive_line CHECK (line_no > 0 AND packs > 0),
            CONSTRAINT ck_sale_line_base_price
                CHECK (unit_price >= 0 AND unit_price < 1000000000000 AND unit_price = trunc(unit_price, 4)),
            CONSTRAINT fk_sale_line_business_id_sale_ref_sale
                FOREIGN KEY(business_id, sale_ref)
                REFERENCES distri.sale (business_id, sale_ref)
        )
    """)
    op.execute(
        "CREATE INDEX ix_sale_line_business_id_sku ON distri.sale_line (business_id, sku)"
    )

    op.execute("""
        CREATE TABLE distri.customer_return (
            business_id UUID NOT NULL,
            return_ref VARCHAR(80) NOT NULL,
            sale_ref VARCHAR(80) NOT NULL,
            line_no INTEGER NOT NULL,
            units BIGINT NOT NULL,
            damaged BIGINT NOT NULL,
            request_key VARCHAR(128) NOT NULL,
            payload_hash VARCHAR(64) NOT NULL,
            actor VARCHAR(80) NOT NULL,
            posted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            CONSTRAINT pk_customer_return PRIMARY KEY (business_id, return_ref),
            CONSTRAINT uq_customer_return_business_id_request_key UNIQUE (business_id, request_key),
            CONSTRAINT ck_customer_return_request_key
                CHECK (request_key <> '' AND request_key = btrim(request_key)),
            CONSTRAINT ck_customer_return_payload_hash CHECK (payload_hash COLLATE "C" ~ '^[0-9a-f]{64}$'),
            CONSTRAINT ck_customer_return_actor_present CHECK (btrim(actor) <> ''),
            CONSTRAINT ck_customer_return_return_ref_present CHECK (btrim(return_ref) <> ''),
            CONSTRAINT fk_customer_return_business_id_sale_ref_line_no_sale_line
                FOREIGN KEY(business_id, sale_ref, line_no)
                REFERENCES distri.sale_line (business_id, sale_ref, line_no),
            CONSTRAINT ck_customer_return_inspection CHECK (units > 0 AND damaged BETWEEN 0 AND units)
        )
    """)
    op.execute(
        "CREATE INDEX ix_customer_return_business_id_sale_ref_line_no ON distri.customer_return (business_id, sale_ref, line_no)"
    )

    op.execute("""
        CREATE TABLE distri.receipt_line (
            business_id UUID NOT NULL,
            receipt_ref VARCHAR(80) NOT NULL,
            invoice_ref VARCHAR(80) NOT NULL,
            invoice_line_no INTEGER NOT NULL,
            damaged BIGINT NOT NULL,
            sku VARCHAR(80) NOT NULL,
            pack VARCHAR(80) NOT NULL,
            factor INTEGER NOT NULL,
            packs INTEGER NOT NULL,
            units BIGINT GENERATED ALWAYS AS (CAST(packs AS bigint) * factor) STORED NOT NULL,
            batch VARCHAR(80),
            expires_on DATE,
            line_no INTEGER NOT NULL,
            CONSTRAINT pk_receipt_line PRIMARY KEY (business_id, receipt_ref, line_no),
            CONSTRAINT fk_receipt_line_business_id_sku_pack_factor_packaging
                FOREIGN KEY(business_id, sku, pack, factor)
                REFERENCES distri.packaging (business_id, sku, pack, factor),
            CONSTRAINT ck_receipt_line_positive_line CHECK (line_no > 0 AND packs > 0),
            CONSTRAINT fk_receipt_line_document
                FOREIGN KEY(business_id, receipt_ref, invoice_ref)
                REFERENCES distri.receipt (business_id, receipt_ref, invoice_ref),
            CONSTRAINT fk_receipt_line_billed_sku
                FOREIGN KEY(business_id, invoice_ref, invoice_line_no, sku)
                REFERENCES distri.invoice_line (business_id, invoice_ref, line_no, sku),
            CONSTRAINT ck_receipt_line_damage CHECK (damaged BETWEEN 0 AND units)
        )
    """)
    op.execute(
        "CREATE INDEX ix_receipt_line_business_id_invoice_ref_invoice_line_no ON distri.receipt_line (business_id, invoice_ref, invoice_line_no)"
    )

    # Only physical facts contribute. A returned item retains the original lot.
    op.execute("""
        CREATE VIEW distri.inventory_movement WITH (security_invoker = true) AS
        SELECT business_id, 'opening'::text AS kind, opening_ref AS source_ref,
               1 AS line_no, warehouse, sku, batch, expires_on,
               units AS sellable_delta, 0::bigint AS held_delta, posted_at, actor, request_key
          FROM distri.opening_stock
        UNION ALL
        SELECT business_id, 'receipt', receipt_ref, line_no, warehouse, sku, batch,
               expires_on, units - damaged, damaged, posted_at, actor, request_key
          FROM distri.receipt_line JOIN distri.receipt USING (business_id, receipt_ref)
        UNION ALL
        SELECT business_id, 'sale', sale_ref, line_no, warehouse, sku, batch,
               expires_on, -units, 0, posted_at, actor, request_key
          FROM distri.sale_line JOIN distri.sale USING (business_id, sale_ref)
        UNION ALL
        SELECT business_id, 'return', r.return_ref, line_no, s.warehouse, l.sku,
               l.batch, l.expires_on, r.units - r.damaged, r.damaged, r.posted_at,
               r.actor, r.request_key
          FROM distri.customer_return r
          JOIN distri.sale_line l USING (business_id, sale_ref, line_no)
          JOIN distri.sale s USING (business_id, sale_ref)
    """)
    op.execute("""
        CREATE VIEW distri.stock_balance WITH (security_invoker = true) AS
        SELECT business_id, warehouse, sku, sum(sellable_delta) AS sellable,
               sum(held_delta) AS held, sum(sellable_delta + held_delta) AS on_site
          FROM distri.inventory_movement
         GROUP BY business_id, warehouse, sku
    """)
    op.execute("""
        CREATE VIEW distri.supplier_discrepancy WITH (security_invoker = true) AS
        WITH deliveries AS (
            SELECT business_id, invoice_ref, invoice_line_no AS line_no,
                   sum(units) AS received, sum(damaged) AS damaged
              FROM distri.receipt_line
             GROUP BY business_id, invoice_ref, invoice_line_no
        ), reconciliation AS (
            SELECT business_id, invoice_ref, line_no, sku, supplier, currency,
                   unit_price, units AS billed, coalesce(received, 0) AS received,
                   coalesce(damaged, 0) AS damaged, c.invoice_ref IS NOT NULL AS closed,
                   CASE WHEN c.invoice_ref IS NULL THEN 0
                        ELSE units - coalesce(received, 0) END AS shortage
              FROM distri.invoice_line JOIN distri.purchase_invoice USING (business_id, invoice_ref)
              LEFT JOIN deliveries USING (business_id, invoice_ref, line_no)
              LEFT JOIN distri.delivery_closure c USING (business_id, invoice_ref)
        )
        SELECT *, (damaged + shortage) * unit_price AS amount FROM reconciliation
    """)

    # Each document must be complete at commit. Positive, unique and bounded
    # line numbers leave no spare slots for new postings under an old request.
    op.execute("""
        CREATE FUNCTION distri.check_document() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, distri, pg_temp AS $$
        DECLARE actual bigint;
        BEGIN
            CASE TG_TABLE_NAME
                WHEN 'purchase_invoice' THEN
                    SELECT count(*) INTO actual FROM invoice_line
                     WHERE business_id = NEW.business_id AND invoice_ref = NEW.invoice_ref;
                WHEN 'receipt' THEN
                    SELECT count(*) INTO actual FROM receipt_line
                     WHERE business_id = NEW.business_id AND receipt_ref = NEW.receipt_ref;
                WHEN 'sale' THEN
                    SELECT count(*) INTO actual FROM sale_line
                     WHERE business_id = NEW.business_id AND sale_ref = NEW.sale_ref;
            END CASE;
            IF actual <> NEW.line_count THEN
                RAISE EXCEPTION 'Incomplete document' USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("REVOKE EXECUTE ON FUNCTION distri.check_document() FROM PUBLIC")
    for table in ("purchase_invoice", "receipt", "sale"):
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER complete_{table} AFTER INSERT ON distri.{table}
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            EXECUTE FUNCTION distri.check_document()
        """)

    # A VOLATILE trigger gets a fresh snapshot for the query AFTER each lock.
    # Reject fixed snapshots. Concurrent positive inflows can only increase
    # availability, so only sales need the warehouse/SKU withdrawal lock.
    op.execute("""
        CREATE FUNCTION distri.guard_posting() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, distri, pg_temp AS $$
        DECLARE
            slots integer;
            location text;
            total numeric;
            allowed bigint;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Postings require READ COMMITTED' USING ERRCODE = '25000';
            END IF;

            IF TG_TABLE_NAME IN ('receipt_line', 'delivery_closure') THEN
                PERFORM pg_advisory_xact_lock(hashtextextended(
                    NEW.business_id::text || ':invoice:' || NEW.invoice_ref, 0));
            END IF;

            CASE TG_TABLE_NAME
                WHEN 'delivery_closure' THEN
                    RETURN NULL;
                WHEN 'invoice_line' THEN
                    SELECT line_count INTO slots FROM purchase_invoice
                     WHERE business_id = NEW.business_id AND invoice_ref = NEW.invoice_ref;
                WHEN 'receipt_line' THEN
                    SELECT line_count INTO slots FROM receipt
                     WHERE business_id = NEW.business_id AND receipt_ref = NEW.receipt_ref;
                    IF EXISTS (SELECT FROM delivery_closure
                               WHERE business_id = NEW.business_id AND invoice_ref = NEW.invoice_ref)
                    THEN
                        RAISE EXCEPTION 'Delivery closed' USING ERRCODE = '23514';
                    END IF;
                    SELECT units INTO allowed FROM invoice_line
                     WHERE business_id = NEW.business_id AND invoice_ref = NEW.invoice_ref
                       AND line_no = NEW.invoice_line_no;
                    SELECT sum(units) INTO total FROM receipt_line
                     WHERE business_id = NEW.business_id AND invoice_ref = NEW.invoice_ref
                       AND invoice_line_no = NEW.invoice_line_no;
                    IF total > allowed THEN
                        RAISE EXCEPTION 'Receipt exceeds billing' USING ERRCODE = '23514';
                    END IF;
                WHEN 'sale_line' THEN
                    SELECT line_count, warehouse INTO slots, location FROM sale
                     WHERE business_id = NEW.business_id AND sale_ref = NEW.sale_ref;
                    PERFORM pg_advisory_xact_lock(hashtextextended(
                        NEW.business_id::text || ':sale:' || location || ':' || NEW.sku, 0));
                    IF EXISTS (SELECT FROM stock_balance WHERE business_id = NEW.business_id
                               AND warehouse = location AND sku = NEW.sku AND sellable < 0)
                    THEN
                        RAISE EXCEPTION 'Insufficient sellable stock' USING ERRCODE = '23514';
                    END IF;
                WHEN 'customer_return' THEN
                    PERFORM pg_advisory_xact_lock(hashtextextended(
                        NEW.business_id::text || ':return:' || NEW.sale_ref, 0));
                    SELECT units INTO allowed FROM sale_line
                     WHERE business_id = NEW.business_id AND sale_ref = NEW.sale_ref
                       AND line_no = NEW.line_no;
                    SELECT sum(units) INTO total FROM customer_return
                     WHERE business_id = NEW.business_id AND sale_ref = NEW.sale_ref
                       AND line_no = NEW.line_no;
                    IF total > allowed THEN
                        RAISE EXCEPTION 'Return exceeds sale' USING ERRCODE = '23514';
                    END IF;
                    RETURN NULL;
            END CASE;
            IF NEW.line_no > slots THEN
                RAISE EXCEPTION 'Line outside document' USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("REVOKE EXECUTE ON FUNCTION distri.guard_posting() FROM PUBLIC")
    for table in (
        "invoice_line",
        "receipt_line",
        "delivery_closure",
        "sale_line",
        "customer_return",
    ):
        op.execute(f"""
            CREATE TRIGGER guard_{table} AFTER INSERT ON distri.{table}
            FOR EACH ROW EXECUTE FUNCTION distri.guard_posting()
        """)

    # The application can only read tenant identities and derived values.
    op.execute("""
        GRANT SELECT ON distri.business, distri.inventory_movement,
            distri.stock_balance, distri.supplier_discrepancy TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT ON distri.warehouse, distri.supplier, distri.sku,
            distri.packaging, distri.invoice_line, distri.receipt_line,
            distri.sale_line TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, opening_ref, warehouse, sku, units, request_key, payload_hash, actor, batch, expires_on)
            ON distri.opening_stock TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, invoice_ref, supplier, currency, line_count, request_key, payload_hash, actor)
            ON distri.purchase_invoice TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, sale_ref, warehouse, currency, line_count, request_key, payload_hash, actor)
            ON distri.sale TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, invoice_ref, request_key, payload_hash, actor)
            ON distri.delivery_closure TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, receipt_ref, invoice_ref, warehouse, line_count, request_key, payload_hash, actor)
            ON distri.receipt TO distrisuite_app
    """)
    op.execute("""
        GRANT SELECT, INSERT (business_id, return_ref, sale_ref, line_no, units, damaged, request_key, payload_hash, actor)
            ON distri.customer_return TO distrisuite_app
    """)


def downgrade() -> None:
    """Destructive. Only for empty or disposable environments."""
    op.execute("DROP VIEW distri.supplier_discrepancy")
    op.execute("DROP VIEW distri.stock_balance")
    op.execute("DROP VIEW distri.inventory_movement")
    op.drop_table("receipt_line", schema="distri")
    op.drop_table("customer_return", schema="distri")
    op.drop_table("sale_line", schema="distri")
    op.drop_table("receipt", schema="distri")
    op.drop_table("invoice_line", schema="distri")
    op.drop_table("delivery_closure", schema="distri")
    op.drop_table("sale", schema="distri")
    op.drop_table("purchase_invoice", schema="distri")
    op.drop_table("packaging", schema="distri")
    op.drop_table("opening_stock", schema="distri")
    op.drop_table("warehouse", schema="distri")
    op.drop_table("supplier", schema="distri")
    op.drop_table("sku", schema="distri")
    op.drop_table("business", schema="distri")
    op.execute("DROP FUNCTION distri.guard_posting()")
    op.execute("DROP FUNCTION distri.check_document()")
