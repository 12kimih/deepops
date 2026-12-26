"""earlier_titles: the titles the status messages were posted under before today's
(cluster_tools.cards.status_titles), by report, newest first. cluster_bot.restyle brings an
earlier message to today's, and what finds a message by its title (cluster_bot.tidy, the
disk report's message posted before its key) knows each of them. The old words stand here
alone, quoted (scripts/deepops/terms.py). Python 3.9 or newer, standard library only.
"""

KOREAN = {
    # The first of each until 2026-12-24, when the status channel's one language changed.
    "usage": ("GPU 사용 현황", "일간 GPU 사용"),  # a day's summary until 2026-11-30
    "weekly": ("주간 GPU 사용 현황", "주간 GPU 사용"),  # until 2026-12-06
    "monthly": ("월간 GPU 사용 현황",),
    "disk": ("스토리지 사용 현황", "디스크 사용 현황", "디스크 사용량"),  # until 2026-12-08, 2026-12-06
}
# The English ones without their period's word, until 2026-12-26.
UNDATED = {"usage": "GPU usage", "disk": "Storage usage"}
STATUS = {report: (*filter(None, [UNDATED.get(report)]), *titles) for report, titles in KOREAN.items()}

# The small print under a table with GPU-hours outside Slurm, until 2026-12-26: the figure
# says it now.
OUTSIDE_NOTE = "Unmanaged: GPUs used outside Slurm."
