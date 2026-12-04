# silkreel · 缫丝煮茧纤度封存与丝绞发运台

所属领域：**其它垂类** · 子方向：缫丝·煮茧纤度封存与丝绞发运

## 技术栈

- FastAPI + Vue 3（CDN 静态多页）+ SQLite
- 单服务 Docker，页面与 API 同端口 **13340**
- 环境变量 `SILKREEL_DB`（默认 `/data/silkreel.db`）

## 一键起栈

```bash
docker compose up -d --build
```

浏览器打开 http://localhost:13340/

## 本机开发

```bash
pip install -r requirements.txt
set SILKREEL_DB=data/silkreel.db
uvicorn app:app --reload --port 13340
pytest -q
```

## 账号

| 工号 | 口令 | 角色 |
|------|------|------|
| reeler | silk-demo | 缫丝工（可写） |
| viewer | silk-demo | 巡台（只读） |

## 主链路

茧批分拣锁定 → 煮茧场次 → 纤度曲线封存 → 落丝筒管 → 抱合/切断检 → 丝绞入库 → 出库扣绞余长

不变量：未锁定茧批禁止开煮茧；未封存纤度曲线禁止正式抱合检出证；无合格正式检禁止出库扣余长。

## silkreel-05 · 小箴转速标定与络交班产（戊班）

编号 **silkreel-05**，主链路：**小箴转速未标定禁记正式络交班产**。

- 独核句：**标定章未落，班产禁抬正式栏。小箴只认本班标定回执。**
- 写路径（择定 **乙路径**，单一写路径，禁止双轨）：未标定班产一律进**影子班产匣**
  （`spindle_yields.status='shadow'`，正式栏不增行）；本班标定章落齐后**齐套原子迁入**
  正式栏（同事务删影子、写正式、落日志，失败整体回滚）。
- 戊班禁抄昨班标定章：升正回执的班次/列须与班产行一致，否则 400 拒入。
- 争用面 **标定班产锁 `标定班产锁:{班次}:{列}`**：标定与正式班产升正共用一锁，
  并发双请求只许一成（200），落败方 409 并留 `lost` 痕迹、不写正式行，双成即红。
- 三红分属三服务：`spindle_cal_flow`（标定/锁）、`spindle_yield_flow`（班产闸口/迁移）、
  络交页口径（`yield_board`，未标定绝不刷可记假绿）。
- 测试：`tests/sr_f05_spindle_cal.py`（失败测甲）、`tests/sr_f05_mirage_yield.py`
  （失败测乙）、`tests/sr_f05_race_cal.py`（争用）；并发脚本 `race_sr_f05_cal.py`。
- 五页：标定页 `spindle_cal.html`、络交页 `spindle_yield.html`、总览页 `index.html`、
  筒管页 `bobbin.html`、登录页 `login.html`。

外置纤度仪（`denier_stub`）与煮茧槽温（`bath_stub`）为空桩，须在「外设空桩」页联机后方可开场或纤度仪写点。