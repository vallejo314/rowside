"""Enter the isolated PostgreSQL resource worker."""

from rowside.worker.pg_engine import serve_pg_worker

if __name__ == "__main__":
    serve_pg_worker()
