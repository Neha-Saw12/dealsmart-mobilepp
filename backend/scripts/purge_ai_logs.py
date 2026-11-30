"""AI analysis log retention: delete logs older than AI_LOG_RETENTION_DAYS (the only deletion the append-only trigger
permits, and only inside this purge's transaction). Run daily: .venv/bin/python -m scripts.purge_ai_logs"""
from app.services.assistant import purge_logs
from app.services.ops import main

if __name__ == "__main__":
    main("purge_ai_logs", lambda db: {"deleted": purge_logs(db)})
