---
purpose: 클러스터 상태를 자동으로 알려 드리는 채널입니다: [[reports:names]]. 메시지는 자동으로만 올라옵니다.
topic: [[reports:inline]][[if:help]] | 궁금한 점은 [[#help]]에 남겨 주세요[[end]][[if:ask]] | 궁금한 점은 관리자에게 알려 주세요[[end]]
title: 상태 채널 안내
table: 클러스터 상태: [[reports:names]]
bookmark: :bar_chart: | 모니터링 안내 | guide/monitoring.md
---
# 클러스터 상태

이 채널의 메시지는 모두 자동으로 올라옵니다.

## 올라오는 메시지

[[reports]]

[[events]]

## 고정 메시지

가장 최근 리포트를 종류마다 하나씩 고정해 둡니다.

- [[report:usage]]
- [[report:disk]]
- [[report:weekly]]
- [[report:monthly]]

## [[term:idle_job]]

[[rule:gpu-idle]]

잡의 GPU 사용률, 메모리, 전력은 잡을 제출한 서버에서 `usage gpu <JOBID>`로 보실 수 있습니다.

## 더 자세히

- [모니터링](guide/monitoring.md): 대시보드와 각 수치의 뜻
[[if:help]]- 리포트가 궁금하시면 [[#help]]에 편하게 남겨 주세요[[end]]
[[if:ask]]- 리포트가 궁금하시면 관리자에게 알려 주세요[[end]]
