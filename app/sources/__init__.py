from .adzuna import Adzuna
from .email_alerts import EmailAlerts
from .base import JobSource, Offer, SearchContext, SourceError
from .france_travail import FranceTravail
from .freework import FreeWork
from .hellowork import HelloWork
from .service_public import ServicePublic

SOURCES: list[JobSource] = [FranceTravail(), Adzuna(), HelloWork(), FreeWork(), ServicePublic(), EmailAlerts()]
SOURCES_BY_NAME = {s.name: s for s in SOURCES}

__all__ = ["SOURCES", "SOURCES_BY_NAME", "JobSource", "Offer", "SearchContext", "SourceError"]
