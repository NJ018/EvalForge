from backend.app.core.config import Settings
from backend.app.workers.worker import create_worker

app = create_worker(Settings())
