from apps.gsc.ingest.pages import PagesReport
from apps.gsc.ingest.queries import QueriesReport
from apps.gsc.ingest.totals import TotalsReport

# Report name -> class. Adding a report means adding a line here, not a new command.
REPORTS = {
    "pages": PagesReport,
    "queries": QueriesReport,
    "totals": TotalsReport,
}
