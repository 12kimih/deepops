# DeepOps

[English](README.md) | **한국어**

GPU 서버를 Slurm 또는 Kubernetes 클러스터로 만들고 그 상태를 유지하는 Ansible 플레이북입니다.

DeepOps는 컴퓨터 한 대에서 SSH로 실행합니다. 설정 디렉터리에 서버를 적고, 플레이북을 실행한 뒤, 검사 도구로 결과를 확인합니다. 같은 플레이북을 다시 실행하면 달라진 것만 바뀝니다. 이 저장소는 [NVIDIA DeepOps](https://github.com/NVIDIA/deepops)를 이어서 관리하는 포크입니다.

## 설치하는 것

| 영역 | 포함하는 것 | 안내 |
|---|---|---|
| Slurm 클러스터 | 스케줄러, 사용량 기록, 작업 정책, 노드 상태 점검, 컨테이너 작업(Enroot, Pyxis) | [Slurm](docs/slurm-cluster/README.md) |
| Kubernetes 클러스터 | Kubespray, NVIDIA GPU Operator, 인그레스, 스토리지, 모니터링 | [Kubernetes](docs/k8s-cluster/README.md) |
| GPU 소프트웨어 | 드라이버, 컨테이너 툴킷, DCGM, 모듈로 고르는 여러 CUDA 버전 | [모듈](docs/slurm-cluster/software-modules.md) |
| 계정 | 명부, LDAP, SSH 키, 관리자 권한 | [계정](docs/deepops/accounts.md) |
| 스토리지 | NFS, 임시 공간, 스토리지 한도, IBM Storage Scale 클라이언트 | [NFS](docs/slurm-cluster/slurm-nfs.md) |
| 모니터링 | Prometheus, Grafana, Slack 알림과 보고 | [모니터링](docs/slurm-cluster/slurm-monitor.md) |
| 노드 이미지 | Warewulf 4 이미지로 부팅하는 노드 | [Warewulf](docs/slurm-cluster/warewulf.md) |

구성 요소는 스위치로 켜고 끄며, 대부분은 끄면 설치했던 것도 제거됩니다. 전체 목록은 [구성 요소 표](docs/deepops/choosing-roles-and-playbooks.md)에 있습니다.

## 저장소 구성

DeepOps 하나로 여러 클러스터를 관리합니다. 클러스터마다 자기 이름을 딴 저장소 두 개를 더합니다.

| 저장소 | 내용 | 공개 여부 |
|---|---|---|
| `deepops` (이 저장소) | 코드: 역할, 플레이북, 도구, 문서 사이트 도구 | 공개 |
| `<cluster>-config` | 서버 목록, 설정, 구성원, 암호화한 비밀값. `config/`에 둡니다 | 비공개 |
| `<cluster>-docs` | 사용자가 읽는 사용 가이드. 웹사이트로 공개합니다 | 공개 |

실제 클러스터의 정보는 이 저장소에 넣지 않습니다. [DeepOps 하나로 여러 클러스터 관리하기](docs/deepops/multi-cluster.md)를 참고하세요.

## 필요한 것

- **배포를 실행할 컴퓨터 한 대.** Ubuntu 24.04, Ubuntu 26.04, Rocky Linux 9, Rocky Linux 10 중 하나를 씁니다. 클러스터의 노드여도 됩니다.
- **위 운영체제가 설치된 서버.** `sudo`를 쓸 수 있는 계정으로 SSH 접속이 되어야 합니다. Ubuntu 24.04가 가장 많은 역할을 지원하며, 운영체제별로 아직 안 되는 것은 [플랫폼](docs/deepops/platforms.md)에 있습니다.
- **클러스터마다 스케줄러 하나.** 같은 서버에 Slurm과 Kubernetes를 함께 두는 구성은 지원하지 않습니다.

## 빠른 시작

> 플레이북은 드라이버를 설치하고 서버를 재부팅할 수 있습니다. 중단해도 되는 서버에서만 실행하세요.

1. 코드를 받고 컴퓨터를 준비합니다. 이때 예시를 바탕으로 `config/`도 만들어집니다.

   ```bash
   git clone https://github.com/12kimih/deepops.git
   cd deepops
   git submodule update --init --recursive
   ./scripts/setup.sh
   ```

2. 클러스터를 적습니다. 서버는 `config/inventory`에, 설정은 `config/group_vars/`에 씁니다.

3. 무언가를 바꾸기 전에 준비 상태를 점검합니다.

   ```bash
   uv run python scripts/validation/deepops_doctor.py --json --remote
   ```

4. Slurm을 배포합니다. Kubernetes는 별도 환경을 쓰므로 [전용 가이드](docs/k8s-cluster/README.md)를 따르세요.

   ```bash
   uv run ansible-playbook -K -l slurm-cluster playbooks/slurm-cluster.yml
   ```

5. 클러스터 노드에서 결과를 확인합니다. `"ok": true`가 나와야 정상입니다. 플레이북이 오류 없이 끝난 것만으로는 알 수 없습니다.

   ```bash
   python3 scripts/validation/validate_slurm.py --json
   ```

## 문서

문서는 대부분 영어로 되어 있습니다.

| 하고 싶은 일 | 읽을 문서 |
|---|---|
| 전체 문서 둘러보기 | [문서 목록](docs/README.md) |
| 클러스터 설정하기 | [설정](docs/deepops/configuration.md) |
| 설정을 비공개로 관리하기 | [설정 저장소 관리](docs/deepops/managing-cluster-config.md) |
| 운영 중인 클러스터 업데이트하기 | [업데이트](docs/deepops/update-deepops.md) |
| 클러스터가 잘 되는지 확인하기 | [검사](docs/deepops/validation.md) |
| 고정된 버전 모두 보기 | [버전](docs/deepops/versions.md) |
| AI 에이전트로 운영하기 | [AGENTS.md](AGENTS.md)와 [skills](skills/README.md) |

## 기여하기

버그는 [이 저장소의 이슈](https://github.com/12kimih/deepops/issues)에 알려 주세요. 풀 리퀘스트를 열기 전에 `scripts/check.sh`를 실행하고 [변경 사항 기여하기](AGENTS.md#contributing-changes)를 읽어 주세요. 원래 프로젝트에 맞는 변경은 [CONTRIBUTING.md](CONTRIBUTING.md)의 설명대로 [NVIDIA DeepOps](https://github.com/NVIDIA/deepops)에 보냅니다.

## 라이선스

[BSD 3-Clause](LICENSE). 원저작권은 NVIDIA Corporation에 있습니다.
