import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    dsn: str
    jwt_key: str
    webhook_secret: str
    evaluation: bool = False
    radius_m: int = 5000
    workers: int = 2
    support_per_minute: int = 30
    demo: bool = False

    @classmethod
    def load(cls):
        settings = cls(
            dsn=os.environ["DATABASE_URL"],
            jwt_key=os.environ["JWT_SECRET"],
            webhook_secret=os.environ["WEBHOOK_SECRET"],
            evaluation=os.getenv("ENABLE_EVAL", "").lower() in {"1", "true", "yes"},
            radius_m=int(os.getenv("DISPATCH_RADIUS_M", "5000")),
            workers=int(os.getenv("DISPATCH_WORKERS", "2")),
            support_per_minute=int(os.getenv("SUPPORT_PER_MINUTE", "30")),
            demo=os.getenv("ENABLE_DEMO", "false").lower() in {"1", "true", "yes"},
        )
        if len(settings.jwt_key) < 32 or not settings.webhook_secret:
            raise ValueError("Set a random JWT_SECRET of 32+ characters and a webhook secret")
        if not (0 <= settings.workers <= 8 and 0 < settings.radius_m <= 50000
                and settings.support_per_minute > 0):
            raise ValueError("Invalid worker count, radius or support limit")
        return settings
