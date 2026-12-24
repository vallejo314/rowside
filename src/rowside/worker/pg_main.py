"""Container CLI entrypoint invoking `serve_pg_worker` for the PostgreSQL worker image."""

from rowside.worker.pg_engine import serve_pg_worker

if __name__ == "__main__":
    serve_pg_worker()
