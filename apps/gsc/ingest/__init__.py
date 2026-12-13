from apps.gsc.ingest.page_totals import PageTotalsReport
from apps.gsc.ingest.pages import PagesReport
from apps.gsc.ingest.queries import QueriesReport
from apps.gsc.ingest.totals import TotalsReport

# Report name -> class. Adding a report means adding a line here, not a new command.
REPORTS = {
    "page_totals": PageTotalsReport,
    "pages": PagesReport,
    "queries": QueriesReport,
    "totals": TotalsReport,
}
