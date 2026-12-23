# SMT2020 LVHM FAB Simulator — V1

현재 작업 경로는 SMT2020 LVHM 기반의 분포 이송 V1 생산 시뮬레이터입니다. V2 OHT·Rail 구현과 최종 검토 도면은 [복원용 스냅샷](archive/v2/README.md)에 보관했습니다. 현재 V2는 활성 실행 경로가 아닙니다. 원본 Excel과 이전 `outputs/`는 유지했습니다.

전체 생산 흐름, 가공·정비·Dispatching 제약과 KPI 범위는 [현재 프로젝트 안내](docs/PROJECT_CURRENT_GUIDE.md)를 참고하세요. [공정 검증 기록](docs/process_verification.md)과 [Claude Code 인수인계](docs/CLAUDE_CODE_HANDOFF.md)도 함께 유지합니다.

## 모델

- Lot은 Excel의 `Lotrelease - variable due dates`와 선택적 Engineering 시트를 따라 투입되고 각 제품 Route를 따른다. Release 시각을 Dispatching으로 조절하지 않는다.
- 물리 공정 간 이송은 `Transport` 시트의 분포를 따른다. 기본 데이터의 Fab→Fab는 Uniform 5~10분이다. 첫 공정 투입과 최종 완료의 이송시간은 0이다.
- ToolGroup 공용 대기열에서 현재 가능한 Lot과 호기를 선택한다. 개별 OHT 및 설비 IN/OUT Port는 없다.
- Table·Batch·Cascading, Setup, Sampling, Delay, CQT, LTL, PM과 고장을 구현했다. Rework는 적용하지 않는다. Chamber 실제 개수를 모델링하지 않는다.
- 정책은 `fifo`, `edd`, `spt`, `lpt`, `sptssu`, `cqt`, `dataset`이다. 점수는 `FAB_Model/dispatch_policy.py`에 정의하며 실제 가능한 후보에서 즉시 배정한다.

## 실행

```powershell
cd "FAB Simulator 폴더 경로"

# 경량 진단: 180일 전체를 일별 저장, LPT 1회
.venv/Scripts/python.exe scripts/warmup_diagnostics.py --v1 --days 180 --policies lpt --seed 42 --replications 1 --progress --output outputs

# 상세 실행: 180일 중 앞 90일 이후 KPI, 기본 Drain 끔
.venv/Scripts/python.exe main.py --v1 --days 180 --warmup-days 90 --policy edd --seed 42 --progress --output outputs

# 선택: 고장 끔, PM은 유지
.venv/Scripts/python.exe main.py --v1 --days 3 --warmup-days 0 --policy edd --no-breakdown --output outputs
```

경량 진단은 앞부분을 자동으로 제외하지 않는다. 예를 들어 90일 Warm-up 비교는 실행 완료 후 `daily.csv`에서 90~180일을 집계해야 한다. `lots.csv`에는 완료 Lot의 TAT와 종료 시 미완료 Lot 상태가 있으며 이벤트 DB와 영상은 기록하지 않는다.

상세 실행의 `--drain`은 투입 기간 종료 후 남은 Lot을 정해진 한도까지 처리한다. 기본은 관측 종료 시 멈추며, 완료 Lot만의 평균 TAT와 미완료 Lot을 구분해야 한다. V1 실시간 Gantt는 현재 `--no-breakdown --live-gantt` 조건에서 지원한다. 새 상세 결과의 배정 관련 파일은 `dispatch_assignments.csv`, `fixed_pm.csv`, `dispatch_summary.json`이다. 과거 `stage1_*` 결과는 이름을 변경하지 않았다.

고장 없는 상세 실행은 같은 폴더에 `gantt.html`과 `gantt_trace.json`을 저장한다. 재생 화면은 이전 V2 OHT 재생 화면을 기반으로 하며, V1의 합성 설비 좌표와 실제 설비 상태 이력을 표시한다. 설비 확대·드래그·선택, 이력 가로 스크롤과 현재 시각 점선을 제공한다. 이력은 Lot별 계획표가 아니라 설비 상태 기록이다. 실시간 실행은 위 상세 명령에 `--live-gantt`를 추가한다. 이미 저장된 상세 결과는 아래 명령으로 원본을 변경하지 않고 새 화면을 만들 수 있다.

```powershell
.venv/Scripts/python.exe scripts/render_v1_gantt.py "기존 실행 폴더/gantt_trace.json"
```

새 화면은 같은 폴더의 `gantt_v1.html`이다. 기존 파일 덮어쓰기는 허용하지 않는다. 과거 trace에 상태 이력이 없으면 상위 실험 폴더의 `simulation.sqlite`에서 같은 실행 ID를 찾아 사용한다. 경량 진단에는 상세 이력이 없으므로 이를 Gantt로 복원할 수 없다. 현재 고장 포함 실행은 V1 Gantt 생성을 지원하지 않는다.

결과는 `outputs/` 아래 새 실험 폴더에 저장한다. 같은 시드를 사용해도 정책에 따른 상태·사건 시점은 달라질 수 있다. Warm-up 90일은 이전 비교에 사용한 잠정값이며 정상상태의 입증은 아니다.

## 검증

```powershell
.venv/Scripts/python.exe -m pytest -q tests
```

V2 재사용에는 보관본을 별도 작업 폴더에 복원하고 입력 데이터와 의존성을 준비해야 한다. 현재 `--v2` 옵션은 제공하지 않는다. 과거 결과 및 자료의 이름은 이력으로 유지한다.
