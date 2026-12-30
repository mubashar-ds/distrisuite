"""Process-local, lazy synchronous database access."""

from contextlib import asynccontextmanager
from threading import Lock

from fastapi import FastAPI, Request
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from distri.api.errors import Problem
from distri.db.config import DatabaseSettings
from distri.db.session import create_app_engine, create_session_factory

# Run as the connected login inside each business transaction, including
# fresh sessions used for retries. No access to the migration schema is needed.
_CAPABILITIES = text("""
    SELECT current_database() = 'distrisuite'
       AND session_user = 'distrisuite_app' AND current_user = session_user
       AND current_setting('transaction_isolation') = 'read committed'
       AND current_setting('session_replication_role') = 'origin'
       AND has_schema_privilege('distri','USAGE')
       AND NOT has_schema_privilege('distri','CREATE')
       AND NOT pg_has_role(current_user,'distrisuite_owner','MEMBER')
       AND NOT has_function_privilege('distri.onboard(jsonb)','EXECUTE')
       AND EXISTS (
           SELECT FROM pg_proc WHERE oid = 'distri.onboard(jsonb)'::regprocedure
             AND proowner = 'distrisuite_owner'::regrole AND prosecdef
       )
       AND NOT has_column_privilege('distri.business','onboarding_hash','SELECT')
       AND NOT EXISTS (
           SELECT FROM (VALUES ('business'),('warehouse'),('supplier'),('sku'),
                               ('packaging'),('opening_stock')) AS admin(rel)
           WHERE has_any_column_privilege('distri.' || rel,'INSERT,UPDATE,REFERENCES')
              OR has_table_privilege('distri.' || rel,'DELETE,TRUNCATE,TRIGGER')
       )
       AND NOT EXISTS (
           SELECT FROM (VALUES ('warehouse'),('supplier'),('sku'),('packaging'),
                               ('purchase_invoice'),('invoice_line'),('receipt'),('receipt_line'),
                               ('delivery_closure'),('inventory_movement'),('stock_balance'),
                               ('supplier_discrepancy'),('opening_stock'),('sale'),('sale_line'),
                               ('customer_return')) AS required(rel)
           WHERE NOT has_table_privilege('distri.' || rel,'SELECT')
       )
       AND NOT EXISTS (
           SELECT FROM (VALUES
             ('sale', ARRAY['business_id','sale_ref','warehouse','currency','line_count',
                'actor','request_key','payload_hash']),
             ('sale_line', ARRAY['business_id','sale_ref','line_no','sku','pack','factor',
                'packs','unit_price','batch','expires_on']),
             ('customer_return', ARRAY['business_id','return_ref','sale_ref','line_no',
                'units','damaged','actor','request_key','payload_hash']),
             ('purchase_invoice', ARRAY['business_id','invoice_ref','supplier','currency',
                'line_count','actor','request_key','payload_hash']),
             ('receipt', ARRAY['business_id','receipt_ref','invoice_ref','warehouse',
                'line_count','actor','request_key','payload_hash']),
             ('receipt_line', ARRAY['business_id','receipt_ref','invoice_ref','invoice_line_no',
                'line_no','sku','pack','packs','factor','damaged','batch','expires_on']),
             ('delivery_closure', ARRAY['business_id','invoice_ref','actor','request_key','payload_hash']),
             ('invoice_line', ARRAY['business_id','invoice_ref','line_no','sku',
                'pack','factor','packs','unit_price'])
           ) AS writable(rel, columns), unnest(columns) AS field(col)
           WHERE NOT has_column_privilege('distri.' || rel, col, 'INSERT')
       )
       AND NOT EXISTS (
           SELECT FROM (VALUES ('purchase_invoice'),('invoice_line'),('receipt'),
                               ('receipt_line'),('delivery_closure'),('sale'),
                               ('sale_line'),('customer_return')) AS facts(rel)
           WHERE has_any_column_privilege('distri.' || rel,'UPDATE,REFERENCES')
              OR has_table_privilege('distri.' || rel,'DELETE,TRUNCATE,TRIGGER')
       )
       AND NOT EXISTS (
           SELECT FROM (VALUES ('purchase_invoice'),('receipt'),('delivery_closure'),
                               ('sale'),('customer_return')) AS postings(rel)
           WHERE has_column_privilege('distri.' || rel,'posted_at','INSERT')
       )
       AND 2 = (
           SELECT count(*) FROM pg_constraint
           WHERE (conrelid, conname) IN (
             ('distri.sale'::regclass,'uq_sale_business_id_request_key'),
             ('distri.customer_return'::regclass,'uq_customer_return_business_id_request_key'))
             AND pg_get_constraintdef(oid) = 'UNIQUE (business_id, request_key)'
       )
       AND EXISTS (
           SELECT FROM pg_proc WHERE oid = 'distri.guard_posting()'::regprocedure
             AND provolatile = 'v' AND proowner = 'distrisuite_owner'::regrole
       )
       -- tgtype 5 denotes a row-level AFTER INSERT trigger.
       AND 5 = (
           SELECT count(*) FROM pg_trigger
           WHERE (tgrelid, tgname) IN (
             ('distri.invoice_line'::regclass,'guard_invoice_line'),
             ('distri.sale_line'::regclass,'guard_sale_line'),
             ('distri.customer_return'::regclass,'guard_customer_return'),
             ('distri.receipt_line'::regclass,'guard_receipt_line'),
             ('distri.delivery_closure'::regclass,'guard_delivery_closure'))
             AND tgfoid = 'distri.guard_posting()'::regprocedure
             AND tgtype = 5 AND tgqual IS NULL AND tgenabled IN ('A','O')
       )
       AND 3 = (
           SELECT count(*) FROM pg_trigger
           WHERE (tgrelid, tgname) IN (
             ('distri.purchase_invoice'::regclass,'complete_purchase_invoice'),
             ('distri.sale'::regclass,'complete_sale'),
             ('distri.receipt'::regclass,'complete_receipt'))
             AND tgfoid = 'distri.check_document()'::regprocedure
             AND tgtype = 5 AND tgqual IS NULL AND tgenabled IN ('A','O')
             AND tgdeferrable AND tginitdeferred
       )
       AND 3 = (
           SELECT count(*) FROM pg_attribute JOIN pg_attrdef
             ON adrelid = attrelid AND adnum = attnum
           WHERE attrelid IN ('distri.invoice_line'::regclass,'distri.receipt_line'::regclass,
                              'distri.sale_line'::regclass)
             AND attname='units' AND attgenerated='s' AND NOT attisdropped
             AND pg_get_expr(adbin, adrelid) = '((packs)::bigint * factor)'
       )
       AND 5 = (
           SELECT count(*) FROM pg_attribute JOIN pg_attrdef
             ON adrelid = attrelid AND adnum = attnum
           WHERE attrelid IN ('distri.purchase_invoice'::regclass,'distri.receipt'::regclass,
                              'distri.delivery_closure'::regclass,'distri.sale'::regclass,
                              'distri.customer_return'::regclass)
             AND attname='posted_at' AND attnotnull AND NOT attisdropped
             AND pg_get_expr(adbin, adrelid) = 'now()'
       )
""")


def verify_contract(session, transaction, connection):
    try:
        compatible = connection.scalar(_CAPABILITIES)
    except SQLAlchemyError:
        raise Problem(503, "DATABASE_UNAVAILABLE") from None
    if compatible is not True:
        raise Problem(503, "DATABASE_UNAVAILABLE")


def build_engine() -> Engine:
    return create_app_engine(DatabaseSettings(), operational=True)


class Database:
    def __init__(self):
        self.lock = Lock()
        self.factory: sessionmaker | None = None
        self.engine: Engine | None = None

    def sessions(self) -> sessionmaker:
        with self.lock:
            if self.factory is None:
                self.engine = build_engine()
                self.factory = create_session_factory(self.engine)
                event.listen(self.factory, "after_begin", verify_contract)
            return self.factory

    def dispose(self):
        with self.lock:
            if self.engine is not None:
                self.engine.dispose()
                self.engine = None
                self.factory = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    database = app.state.database
    try:
        yield
    finally:
        database.dispose()


def sessions(request: Request) -> sessionmaker:
    try:
        return request.app.state.database.sessions()
    except (ValueError, OSError, SQLAlchemyError):
        raise Problem(503, "DATABASE_UNAVAILABLE") from None
