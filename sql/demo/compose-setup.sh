#!/bin/sh
set -eu
umask 077
psql --host=127.0.0.1 --username=postgres --dbname=rowside_demo --no-psqlrc --set=ON_ERROR_STOP=1 <<'SQL'
\getenv reader_password ROWSIDE_PG_READER_PASSWORD
ALTER ROLE rowside_reader PASSWORD :'reader_password';
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;
SQL
psql --host=127.0.0.1 --username=postgres --dbname=rowside_demo --no-psqlrc \
  --set=ON_ERROR_STOP=1 --file=/upgrade-orders.sql
reader() {
  PGPASSWORD="$ROWSIDE_PG_READER_PASSWORD" psql --host=127.0.0.1 --username=rowside_reader \
    --dbname="$1" --no-psqlrc --set=ON_ERROR_STOP=1 --tuples-only --no-align --command="$2"
}
[ "$(reader rowside_demo 'SELECT count(*) FROM demo.orders;')" = "400" ]
if reader postgres 'SELECT current_database();' >/dev/null 2>&1; then
  echo 'The reader can reach another database' >&2
  exit 1
fi
if reader template1 'SELECT current_database();' >/dev/null 2>&1; then
  echo 'The reader can reach another database' >&2
  exit 1
fi
if reader rowside_demo "INSERT INTO demo.customers (customer_id, customer_name, segment) SELECT 0, 'probe', 'probe' WHERE false;" >/dev/null 2>&1; then
  echo 'The reader can insert rows' >&2
  exit 1
fi
if reader rowside_demo 'UPDATE demo.customers SET customer_name = customer_name WHERE false;' >/dev/null 2>&1; then
  echo 'The reader can update rows' >&2
  exit 1
fi
if reader rowside_demo 'DELETE FROM demo.customers WHERE false;' >/dev/null 2>&1; then
  echo 'The reader can delete rows' >&2
  exit 1
fi
if reader rowside_demo 'BEGIN; CREATE TABLE demo.rowside_setup_probe (value integer); ROLLBACK;' >/dev/null 2>&1; then
  echo 'The reader can create tables' >&2
  exit 1
fi
if reader rowside_demo 'SELECT * FROM pg_authid LIMIT 1;' >/dev/null 2>&1; then
  echo 'The reader can read protected catalogs' >&2
  exit 1
fi
[ "$(psql --host=127.0.0.1 --username=postgres --dbname=rowside_demo --no-psqlrc --set=ON_ERROR_STOP=1 --tuples-only --no-align --command="SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql';")" = "0" ]
[ "$(psql --host=127.0.0.1 --username=postgres --dbname=rowside_demo --no-psqlrc --set=ON_ERROR_STOP=1 --tuples-only --no-align --command="SELECT count(*) FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema');")" = "0" ]
printf '%s\n' "$ROWSIDE_PG_READER_PASSWORD" > /local/pg-demo-reader.secret
