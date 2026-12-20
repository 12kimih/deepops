# DeepOps

[English](README.md) | **한국어**

GPU 서버로 Slurm 또는 Kubernetes 클러스터를 구축하고 유지하는 Ansible 플레이북입니다.

DeepOps는 컴퓨터 한 대에서 SSH로 서버를 관리합니다. 설정 디렉터리에 서버를 등록하고 플레이북을 실행한 뒤 검사 도구로 결과를 확인합니다. 같은 플레이북을 다시 실행하면 달라진 부분만 반영됩니다. 이 저장소는 [NVIDIA DeepOps](https://github.com/NVIDIA/deepops)를 이어받아 관리하는 포크입니다.

## 설치 항목

| 영역 | 내용 | 문서 |
|---|---|---|
| Slurm 클러스터 | 스케줄러, 사용량 기록, 잡 정책, 노드 상태 점검, 컨테이너 잡(Enroot, Pyxis) | [Slurm](docs/slurm-cluster/README.md) |
| Kubernetes 클러스터 | Kubespray, NVIDIA GPU Operator, 인그레스, 스토리지, 모니터링 | [Kubernetes](docs/k8s-cluster/README.md) |
| GPU 소프트웨어 | 드라이버, 컨테이너 툴킷, DCGM, 모듈로 제공하는 여러 CUDA 버전 | [모듈](docs/slurm-cluster/software-modules.md) |
| 계정 | 명부, LDAP, SSH 키, 관리자 권한 | [계정](docs/deepops/accounts.md) |
| 스토리지 | NFS, 임시 공간, 스토리지 한도, IBM Storage Scale 클라이언트 | [NFS](docs/slurm-cluster/slurm-nfs.md) |
| 모니터링 | Prometheus, Grafana, Slack 알림과 보고 | [모니터링](docs/slurm-cluster/slurm-monitor.md) |
| 노드 이미지 | Warewulf 4 이미지 부팅 | [Warewulf](docs/slurm-cluster/warewulf.md) |

구성 요소는 설정값으로 켜고 끕니다. 대부분은 끄면 이미 설치된 것까지 제거됩니다. 전체 목록은 [구성 요소 표](docs/deepops/choosing-roles-and-playbooks.md)를 참고하세요.

## 저장소 내용

| 경로 | 내용 |
|---|---|
| `playbooks/` | 배포가 실행하는 플레이북: 클러스터 전체 배포와 구성 요소별 배포 |
| `roles/` | 플레이북이 적용하는 역할. 구성 요소마다 하나 |
| `config.example/` | 클러스터 설정의 시작점 |
| `scripts/` | 설치, 배포, 검사, 문서와 사이트 도구 |
| `docs/` | 각 부분의 동작과 설정 방법 |
| `skills/` | AI 에이전트용 절차와 실패했을 때의 대응 |
| `conformance/` | 외부 패키지마다 공식 문서가 요구하는 것과 그것을 지키는 코드 |
| `tests/` | `scripts/check.sh`가 실행하는 테스트 |

## 관련 저장소

DeepOps 하나로 여러 클러스터를 관리합니다. 클러스터마다 클러스터 이름으로 시작하는 저장소 두 개가 추가로 필요합니다.

| 저장소 | 내용 | 공개 범위 |
|---|---|---|
| `deepops` (이 저장소) | 코드: 역할, 플레이북, 도구, 문서 사이트 도구 | 공개 |
| `<cluster>-config` | 서버 목록, 설정, 구성원, 암호화한 비밀값. `config/`에 배치 | 비공개 |
| `<cluster>-docs` | 사용자용 가이드. 웹사이트로 공개 | 공개 |

이 저장소에는 실제 클러스터의 정보를 넣지 않습니다. [DeepOps 하나로 여러 클러스터 관리하기](docs/deepops/multi-cluster.md)를 참고하세요.

## 준비물

- **배포를 실행할 컴퓨터 한 대.** 운영체제는 Ubuntu 24.04, Ubuntu 26.04, Rocky Linux 9, Rocky Linux 10 중 하나입니다. 클러스터의 노드를 써도 됩니다.
- **위 운영체제가 설치된 서버.** `sudo`를 쓸 수 있는 계정으로 SSH 접속이 되어야 합니다. 지원하는 역할은 Ubuntu 24.04가 가장 많습니다. 운영체제별 미지원 항목은 [플랫폼](docs/deepops/platforms.md)을 참고하세요.
- **클러스터마다 스케줄러 하나.** 한 서버에 Slurm과 Kubernetes를 함께 설치할 수 없습니다.

## 빠른 시작

> 플레이북은 드라이버를 설치하고, 서버를 재부팅하기도 합니다. 중단해도 되는 서버에만 실행하세요.

1. 코드를 내려받고 실행 환경을 준비합니다. 예시 설정을 복사한 `config/`도 함께 만들어집니다.

   ```bash
   git clone https://github.com/12kimih/deepops.git
   cd deepops
   git submodule update --init --recursive
   ./scripts/setup.sh
   ```

2. 클러스터 정보를 입력합니다. 서버는 `config/inventory`, 설정은 `config/group_vars/`에 작성합니다.

3. 배포 전에 준비 상태를 점검합니다.

   ```bash
   uv run python scripts/validation/deepops_doctor.py --json --remote
   ```

4. Slurm을 배포합니다. Kubernetes는 별도 환경을 쓰므로 [전용 가이드](docs/k8s-cluster/README.md)를 따르세요.

   ```bash
   uv run ansible-playbook -K -l slurm-cluster playbooks/slurm-cluster.yml
   ```

5. 클러스터 노드에서 결과를 확인합니다. 플레이북이 오류 없이 끝났더라도 `"ok": true`가 나와야 정상입니다.

   ```bash
   python3 scripts/validation/validate_slurm.py --json
   ```

## 문서

문서는 대부분 영어입니다.

| 가이드 | 대상 |
|---|---|
| [문서 목록](docs/README.md) | 전체 문서 찾기 |
| [설정](docs/deepops/configuration.md) | 클러스터 설정 |
| [설정 저장소 관리](docs/deepops/managing-cluster-config.md) | 클러스터 설정을 비공개로 관리하기 |
| [업데이트](docs/deepops/update-deepops.md) | 운영 중인 클러스터 업데이트 |
| [검사](docs/deepops/validation.md) | 클러스터 동작 확인 |
| [버전](docs/deepops/versions.md) | 고정된 버전 전체 |
| [AGENTS.md](AGENTS.md)와 [skills](skills/README.md) | AI 에이전트로 운영하기 |

## 기여

버그는 [이슈](https://github.com/12kimih/deepops/issues)로 알려 주세요. 풀 리퀘스트를 열기 전에 `scripts/check.sh`를 실행하고 [변경 사항 기여하기](AGENTS.md#contributing-changes)를 읽어 주세요. 원본 프로젝트에도 필요한 변경은 [CONTRIBUTING.md](CONTRIBUTING.md)에 따라 [NVIDIA DeepOps](https://github.com/NVIDIA/deepops)로 보내 주세요.

## 라이선스

[BSD 3-Clause](LICENSE). 원저작권은 NVIDIA Corporation에 있습니다.
