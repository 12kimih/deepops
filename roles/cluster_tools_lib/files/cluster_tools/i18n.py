"""Words people read, said in the language of the place they read them.

Messages to people are written in Korean, the language the sites' people read their
notices, DMs and user docs in (scripts/deepops/terms_ko.yml is their glossary), and that
Korean is each message's key (gettext's msgid): tr("GPU 잡 없음"), tr("GPU 잡 {jobs}개 중
유휴 {idle}개").format(...). EN holds the English of each message the terminal shows. Two
places, two languages:

  Slack and docs  Korean: the default, so every notice, card and DM says what it always
                  has, without a call here;
  the terminal    English, as Slurm's own commands and every --help here: the commands
                  people run (sq, qos, usage and its subcommands) set it for their run
                  (cli.Command.parse).

language() sets the language for a block, set_language() for the rest of a process,
current() reads it. A message without its English is said in Korean (never an error a
person sees); tests/cluster-tools-lib/test_i18n.py fails on one, reading every tr("...")
of the package.

Python 3.9 or newer, standard library only.
"""

import contextvars
from contextlib import contextmanager

EN_LANG, KO_LANG = "en", "ko"
DEFAULT = KO_LANG
_LANGUAGE = contextvars.ContextVar("cluster_tools_language", default=DEFAULT)

# The English of each message, by its Korean.
EN = {
    "메모리 {size}": "memory {size}",
    "메모리 (속도 저하) {size}": "memory (slowed) {size}",
    "{share}, 누적 {held}": "{share}, {held} in total",
    "GPU 유휴 잡": "Idle GPU jobs",
    "스토리지 한도": "Storage limit",
    "/scratch 정리": "/scratch purge",
    "공유 스토리지 I/O 과다 점유": "Shared storage I/O",
    "로그인 노드 한도": "Login node limits",
    "SSH 접속 빈도": "SSH session rate",
    "컴퓨팅 노드의 Slurm 잡 밖 컨테이너": "Containers outside jobs",
    "컨테이너 이미지 정리": "Container image cleanup",
    "터널 프로그램": "Tunnel programs",
    "Slurm 잡 밖 GPU 프로세스": "GPU processes outside jobs",
    "컴퓨팅 노드의 Slurm 잡 밖 프로세스": "Processes outside jobs",
    "외부 새 접속 빈도": "New outbound connections",
    "노드당 GPU 수": "GPUs per node",
    "실행 불가 잡": "Jobs that can never run",
    "실행 자원 한도": "Running job limits",
    "제출 잡 한도": "Submitted job limit",
    "계정 종료": "Account end",
    "금지": "forbidden",
    "금지 (종료 필요)": "forbidden (must stop)",
    "Prometheus 주소 없음": "no Prometheus address",
    "Slurm 응답 없음": "Slurm did not answer",
    "이 계정으로 읽기 불가": "not readable by this account",
    "이 노드에 파일 없음": "no file on this node",
    "Prometheus 응답 없음": "Prometheus did not answer",
    "확인 실패": "check failed",
    "GPU 잡 없음": "no GPU job",
    "GPU 잡 {jobs}개 중 유휴 {idle}개": "{idle} of {jobs} GPU jobs idle",
    "GPU 유휴 {hours:g}시간에 자동 취소 ({ids})": "cancelled after {hours:g} h idle ({ids})",
    "할당된 GPU 중 하나라도 사용률이 {hours:g}시간 넘게 {util} (이상 감지 GPU 제외)": "any allocated GPU at {util} for over {hours:g} h (faulty GPUs aside)",
    "{percent} 이하": "{percent} or less",
    "한도 적용 파일시스템 없음": "no limited filesystem",
    "{used} ({over} 초과)": "{used} ({over} over)",
    "{where} 프로젝트 {project}": "{where} project {project}",
    " (내 폴더 {folders}개 {size})": " ({folders} of my folders, {size})",
    "{root} 사용률 {percent:g}% 초과 시 ": "{root} over {percent:g}% full, ",
    "알림": "notice",
    "목록 등재": "listed",
    "{stale}일 미사용 파일, {over}{step} {grace}일 뒤 정리": "files unused for {stale} days, {over}{step}, removed {grace} days later",
    "{days}일 미사용 시 삭제, 디스크 {percent:g}% 초과 시 오래된 것부터": "removed after {days} days unused, the oldest first above {percent:g}% disk use",
    "정리 작업 이틀 넘게 미실행": "the purge has not run for over two days",
    "정리 예정 파일 없음 (미사용 {files} {size})": "nothing due for removal (unused: {files} {size})",
    "정리 예정 파일 없음": "nothing due for removal",
    "삭제 없음": "nothing removed",
    "{day}부터 정리": "removed from {day}",
    "{over}: 누적 {held} 자동 취소 (최근 {window})": "{over}: cancelled after {held} in total (last {window})",
    "잡": "job",
    "로그인 노드 프로세스": "login node process",
    "Prometheus의 I/O 규칙 없음": "no I/O rule in Prometheus",
    "자동 취소 대상": "to be cancelled",
    "이 노드에 세션 없음": "no session on this node",
    "메모리": "memory",
    "프로세스": "processes",
    "노드": "nodes",
    "실행 잡": "running jobs",
    "실행 GPU 잡": "running GPU jobs",
    "{n:,}개": "{n:,}",
    "QoS 전체 {limit}, 사용 중 {all}": "{limit} for the whole QoS, {all} in use",
    "팀 전체 {limit}, 사용 중 {all}": "{limit} for the whole team, {all} in use",
    "한도 도달: 다음 잡 대기": "full: jobs wait",
    "한도 도달: {what}": "at the limit: {what}",
    "초과한 프로세스 종료": "a process past it is killed",
    "새 프로세스 거부": "new processes refused",
    "한도 근접: 속도 저하": "near the limit: slowed at it",
    "본인만 확인 가능": "shown to its owner only",
    "한도 근접": "near the limit",
    "프로세스 {n:,}개": "{n:,} processes",
    "CPU {n:g}개": "{n:g} CPUs",
    "로그인 노드": "login node",
    "{minutes}분에 {count}번": "{count} sessions in {minutes} min",
    "{count}번": "{count}",
    "{until}까지 새 접속 거부": "new sessions refused until {until}",
    ", 반복 차단 {count}번째": ", repeat block {count}",
    "{count}번 도달 시 새 접속 거부": "new sessions refused at {count}",
    "해당 없음": "none",
    "제한 없음": "no limit set",
    "새 잡 제출 거부": "new jobs refused",
    "종료일 없음": "no end date",
    "종료일 {day}": "ends {day}",
    "새 잡 제출 보류, {day}부터 로그인 차단": "new jobs held, login closed from {day}",
    "{day}부터 새 잡 제출 보류": "new jobs held from {day}",
    "{days:,}일 {hours}시간": "{days:,} d {hours} h",
    "{days:,}일": "{days:,} d",
    "{hours}시간 {mins}분": "{hours} h {mins} min",
    "{hours}시간": "{hours} h",
    "{mins}분": "{mins} min",
    "파일 {count}": "{count} files",
    "자동 종료": "ended",
    "차단": "refused",
    "자동 취소": "cancelled",
    "실행 중": "running",
    "Slurm 잡 밖 Docker 컨테이너 {name} 자동 삭제": "Docker container {name} outside Slurm jobs, removed",
    "메모리 한도 {size}": "memory limit {size}",
    "전체 사용자 메모리 한도 {size}": "everyone's memory limit {size}",
    "메모리 한도": "memory limit",
    "{limit} 도달로 로그인 프로세스 {state}": "login {limit} reached, a process {state}",
    "로그인 노드 메모리 한도": "login node memory limit",
    "Slurm 잡 밖 Docker 컨테이너 {n:g}개 {state}": "{n:g} Docker containers outside Slurm jobs, {state}",
    "Slurm 잡 밖 Docker 컨테이너 {state}": "Docker containers outside Slurm jobs, {state}",
    "터널 서비스 접속 {state}": "tunnel service connection {state}",
    "터널 프로그램 {name} {state}": "tunnel program {name} {state}",
    "Slurm 잡 밖 GPU 프로세스 {name} {state} ({device})": "GPU process {name} outside Slurm jobs, {state} ({device})",
    "Slurm 잡 밖 프로세스 {name} {state}": "process {name} outside Slurm jobs, {state}",
    "Slurm 잡 밖 프로세스 {n:g}개 {state}": "{n:g} processes outside Slurm jobs, {state}",
    "Slurm 잡 밖 프로세스 {state}": "processes outside Slurm jobs, {state}",
    "GPU {n:g}장 할당": "{n:g} GPUs allocated",
    "GPU 할당": "GPUs allocated",
    "잡 {id}": "job {id}",
    "노드당 GPU {counts}장": "{counts} GPUs per node",
    "노드당 GPU 수 제한": "GPUs per node limited",
    "대기 중": "waiting",
    ", 제출 후 클러스터 설정이 바뀌어 실행 불가, 다시 제출 필요": ", cannot run since the cluster's settings changed after it was submitted, submit it again",
    "실행 불가": "cannot run",
    "같은 주소로 {per} {rate:g}번": "{rate:g} {per} to one address",
    "초당": "a second",
    "분당": "a minute",
    "시간당": "an hour",
    "하루": "a day",
    "외부 새 접속 거부 중 ({words} 초과)": "new outbound connections refused (over {words})",
    "외부 새 접속 빈도 초과, 새 접속 거부 중": "outbound connection rate exceeded, new connections refused",
    "새 접속: {words}까지": "new sessions: up to {words}",
    "같은 주소로의 새 접속 빈도 제한": "new sessions to one address rate-limited",
    "{day}부터": "from {day}",
    "쓰기 거부": "writes refused",
    "새 잡 제출 보류": "new jobs held",
    "한도 아래로 내려가면 해제": "released once under the limit",
    "한도 {level} 도달": "at the limit {level}",
    "한도 {level} 초과": "over the limit {level}",
    "경고 수준 {level} 초과": "over the warning level {level}",
    ", 한도 {hard}": ", limit {hard}",
    "응답 시간 {at:g}초 초과": "response over {at:g} s",
    "응답 지연": "slow responses",
    "{share} {percent} 이상, {slow} 노드 {nodes}대 이상": "{share} {percent} or more, {slow} on {nodes} or more nodes",
    "I/O 점유율": "I/O share",
    "시행 전 (기록만)": "not yet enforced (recorded only)",
    "로그인 노드 잔여 프로세스": "Leftover processes",
    "로그인 노드 과부하 프로그램": "Programs overloading shared services",
    "Slurm 반복 조회 프로그램": "program polling Slurm",
    "공유 스토리지 용량 측정 프로그램": "program measuring sizes on shared storage",
    "로그인 노드 부하 기준": "login node load thresholds",
    "종료된 계정의 프로세스": "processes of an ended login",
    "장시간 정지된 프로세스(Ctrl-Z)": "process stopped (Ctrl-Z) for long",
    "접속이 끊긴 에디터 서버": "editor server with no connection",
    "장시간 미접속 tmux/screen 세션": "tmux/screen session unattached for long",
    "로그아웃 뒤 남은 유휴 프로세스": "idle process left after logout",
    "부모 프로세스가 회수하지 않은 좀비 프로세스": "zombie process its parent did not reap",
    "{kind} {name} {state}": "{kind} {name}, {state}",
    "{kind} {name}: {state}": "{kind} {name}: {state}",
    "로그인 노드 정리 기준": "login node cleanup thresholds",
}


def current():
    """The language in force: EN_LANG or KO_LANG."""
    return _LANGUAGE.get()


@contextmanager
def language(lang):
    """LANG (EN_LANG or KO_LANG) in force for the block."""
    _check(lang)
    token = _LANGUAGE.set(lang)
    try:
        yield
    finally:
        _LANGUAGE.reset(token)


def set_language(lang):
    """LANG in force from here on, for a process that speaks one language throughout (a
    command people run)."""
    _check(lang)
    _LANGUAGE.set(lang)


def tr(message):
    """MESSAGE (Korean, its own key) in the language in force."""
    if _LANGUAGE.get() == EN_LANG:
        return EN.get(message, message)
    return message


def _check(lang):
    if lang not in (EN_LANG, KO_LANG):
        raise ValueError(f"a language is {EN_LANG} or {KO_LANG}, not {lang!r}")
