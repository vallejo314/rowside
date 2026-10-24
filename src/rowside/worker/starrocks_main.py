"""Enter the isolated StarRocks resource worker."""

from rowside.worker.starrocks_engine import serve_starrocks_worker

if __name__ == "__main__":
    serve_starrocks_worker()
