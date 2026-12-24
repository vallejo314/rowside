"""Container CLI entrypoint invoking `serve_starrocks_worker` for the StarRocks worker image."""

from rowside.worker.starrocks_engine import serve_starrocks_worker

if __name__ == "__main__":
    serve_starrocks_worker()
