"""Restrict application writes and seal atomic initial imports.

The separate setup login is provisioned independently by a database administrator.
No cluster-wide role changes are performed by the migration.
"""

from alembic import op

revision = "b002"
down_revision = "b001"
branch_labels = None
depends_on = None

CATALOGUE = "distri.warehouse, distri.supplier, distri.sku, distri.packaging"
OPENING = "business_id, opening_ref, warehouse, sku, units, request_key, payload_hash, actor, batch, expires_on"


def upgrade() -> None:
    op.execute(f"REVOKE INSERT ON {CATALOGUE} FROM distrisuite_app")
    op.execute(
        f"REVOKE INSERT ({OPENING}) ON distri.opening_stock FROM distrisuite_app"
    )
    # Existing businesses have no seal. They cannot be reopened by this function.
    op.execute("ALTER TABLE distri.business ADD COLUMN onboarding_hash varchar(64)")
    op.execute("REVOKE SELECT ON distri.business FROM distrisuite_app")
    op.execute(
        "GRANT SELECT (business_id, name, time_zone, currency) ON distri.business TO distrisuite_app"
    )
    op.execute("""
        CREATE FUNCTION distri.onboard(input jsonb) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            tenant uuid := (input->>'business_id')::uuid;
            fingerprint text;
            required text[] := ARRAY['business_id','name','currency','time_zone',
                                     'warehouses','suppliers','skus','packaging'];
            collection text;
            fields text[];
            item jsonb;
            field text;
            value text;
            size integer;
        BEGIN
            IF session_user <> 'distrisuite_onboard' OR
               current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Unauthorized setup' USING ERRCODE = '42501';
            END IF;
            -- The setup role may call this function without the CLI. Validate the
            -- original JSON types before jsonb_to_recordset can coerce them.
            IF jsonb_typeof(input) IS DISTINCT FROM 'object'
               OR NOT (input ?& required)
               OR (input - required - 'openings') <> '{}'::jsonb
               OR jsonb_typeof(input->'business_id') <> 'string'
               OR jsonb_typeof(input->'name') <> 'string'
               OR length(input->>'name') NOT BETWEEN 1 AND 200
               OR input->>'name' ~ '(^[[:space:]]|[[:space:]]$|[[:cntrl:]])'
               OR jsonb_typeof(input->'currency') <> 'string'
               OR input->>'currency' NOT IN ('USD','PKR','EUR','GBP','AED','SAR','QAR','OMR','KWD','BHD')
               OR jsonb_typeof(input->'time_zone') <> 'string'
               OR NOT EXISTS (SELECT FROM pg_timezone_names WHERE name=input->>'time_zone')
            THEN
                RAISE EXCEPTION 'Invalid business' USING ERRCODE='23514';
            END IF;

            input := jsonb_build_object('openings','[]'::jsonb) || input;
            FOREACH collection IN ARRAY ARRAY['warehouses','suppliers','skus','packaging','openings']
            LOOP
                IF jsonb_typeof(input->collection) <> 'array' THEN
                    RAISE EXCEPTION 'Invalid collection' USING ERRCODE='23514';
                END IF;
                size := jsonb_array_length(input->collection);
                IF (size=0 AND collection <> 'openings') OR
                   size > (CASE WHEN collection='warehouses' THEN 1000
                                WHEN collection IN ('suppliers','skus') THEN 10000
                                ELSE 50000 END) THEN
                    RAISE EXCEPTION 'Invalid collection size' USING ERRCODE='23514';
                END IF;
                fields := CASE collection
                    WHEN 'warehouses' THEN ARRAY['warehouse','name']
                    WHEN 'suppliers' THEN ARRAY['supplier','name']
                    WHEN 'skus' THEN ARRAY['sku','product_name','base_unit']
                    WHEN 'packaging' THEN ARRAY['sku','pack','factor']
                    WHEN 'openings' THEN ARRAY['opening_ref','warehouse','sku','units']
                END;
                FOR item IN SELECT * FROM jsonb_array_elements(input->collection)
                LOOP
                    IF jsonb_typeof(item) <> 'object' OR NOT (item ?& fields)
                       OR (item - fields - CASE WHEN collection='openings'
                            THEN ARRAY['batch','expires_on'] ELSE ARRAY[]::text[] END) <> '{}'::jsonb
                    THEN
                        RAISE EXCEPTION 'Invalid initial record' USING ERRCODE='23514';
                    END IF;
                    FOR field IN SELECT jsonb_object_keys(item)
                    LOOP
                        value := item->>field;
                        IF field IN ('units','factor') THEN
                            IF jsonb_typeof(item->field) <> 'number'
                               OR value !~ '^[1-9][0-9]*$'
                               OR value::numeric > (CASE WHEN field='units'
                                   THEN 9223372036854775807 ELSE 2147483647 END)
                            THEN
                                RAISE EXCEPTION 'Invalid count' USING ERRCODE='23514';
                            END IF;
                        ELSIF field IN ('batch','expires_on') AND value IS NULL THEN
                            CONTINUE;
                        ELSIF jsonb_typeof(item->field) <> 'string' THEN
                            RAISE EXCEPTION 'Expected text' USING ERRCODE='23514';
                        ELSIF field IN ('name','product_name') THEN
                            IF length(value) NOT BETWEEN 1 AND 200
                               OR value ~ '(^[[:space:]]|[[:space:]]$|[[:cntrl:]])' THEN
                                RAISE EXCEPTION 'Invalid name' USING ERRCODE='23514';
                            END IF;
                        ELSIF field='expires_on' THEN
                            IF value !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                               OR NOT pg_input_is_valid(value,'date') THEN
                                RAISE EXCEPTION 'Invalid expiry' USING ERRCODE='23514';
                            END IF;
                        ELSIF value COLLATE "C" !~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$' THEN
                            RAISE EXCEPTION 'Invalid identifier' USING ERRCODE='23514';
                        END IF;
                    END LOOP;
                END LOOP;
            END LOOP;

            IF EXISTS (
                SELECT s->>'sku' FROM jsonb_array_elements(input->'skus') s
                EXCEPT SELECT p->>'sku' FROM jsonb_array_elements(input->'packaging') p
            ) OR EXISTS (
                SELECT FROM jsonb_array_elements(input->'openings') o
                GROUP BY o->>'warehouse',o->>'sku',o->>'batch',o->>'expires_on'
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION 'Invalid packaging coverage or opening dimensions' USING ERRCODE='23514';
            END IF;
            -- PK, FK and each-factor constraints enforce the remaining relationships
            -- atomically. Hash the validated payload, never a client digest.
            fingerprint := encode(sha256(convert_to(jsonb_strip_nulls(input)::text, 'UTF8')), 'hex');
            INSERT INTO distri.business(business_id,name,time_zone,currency,onboarding_hash)
            VALUES(tenant,input->>'name',input->>'time_zone',input->>'currency',fingerprint)
            ON CONFLICT (business_id) DO NOTHING;
            IF NOT FOUND THEN
                IF EXISTS (SELECT FROM distri.business
                           WHERE business_id=tenant AND onboarding_hash=fingerprint) THEN
                    RETURN false;
                END IF;
                RAISE EXCEPTION 'Business already registered' USING ERRCODE = '23505';
            END IF;
            INSERT INTO distri.warehouse(business_id,warehouse,name)
                SELECT tenant, warehouse, name FROM jsonb_to_recordset(input->'warehouses')
                    AS w(warehouse text, name text);
            INSERT INTO distri.supplier(business_id,supplier,name)
                SELECT tenant, supplier, name FROM jsonb_to_recordset(input->'suppliers')
                    AS s(supplier text, name text);
            INSERT INTO distri.sku(business_id,sku,product_name,base_unit)
                SELECT tenant, sku, product_name, base_unit FROM jsonb_to_recordset(input->'skus')
                    AS p(sku text, product_name text, base_unit text);
            INSERT INTO distri.packaging(business_id,sku,pack,factor)
                SELECT tenant, sku, pack, factor FROM jsonb_to_recordset(input->'packaging')
                    AS p(sku text, pack text, factor integer);
            INSERT INTO distri.opening_stock
                (business_id,opening_ref,warehouse,sku,units,request_key,payload_hash,actor,batch,expires_on)
                SELECT tenant, opening_ref, warehouse, sku, units, opening_ref, fingerprint,
                       session_user, batch, expires_on
                  FROM jsonb_to_recordset(input->'openings')
                    AS o(opening_ref text, warehouse text, sku text, units bigint, batch text, expires_on date);
            RETURN true;
        END $$
    """)
    op.execute("REVOKE EXECUTE ON FUNCTION distri.onboard(jsonb) FROM PUBLIC")


def downgrade() -> None:
    """Disposable testing only. Removes setup evidence and restores broader b001 grants."""
    op.execute("DROP FUNCTION distri.onboard(jsonb)")
    op.execute(
        "REVOKE SELECT (business_id,name,time_zone,currency) ON distri.business FROM distrisuite_app"
    )
    op.execute("ALTER TABLE distri.business DROP COLUMN onboarding_hash")
    op.execute("GRANT SELECT ON distri.business TO distrisuite_app")
    op.execute(f"GRANT INSERT ON {CATALOGUE} TO distrisuite_app")
    op.execute(f"GRANT INSERT ({OPENING}) ON distri.opening_stock TO distrisuite_app")
