# MNR-PHASE-C@R2 — 首屏密度、页面高度与详情定位返修

上一版本：MNR-PHASE-C@R1；审核交付：4c4d5c8、c459489、edf8082（HEAD edf8082）。本次只修两项核心布局验收失败，不重做数据与已通过联动。

## PM 审核结论

R1 暂不通过。工作树干净、31个文件范围合规、3个提交均已说明。PM 独立状态测试4/4、lint、TypeScript、隔离production build通过；候选20个哈希复算一致。1920px fixture 上 NVDA→新闻→催化→关闭→换INTC已独立走通，390px新闻详情链无横向溢出。

### 阻断1：1920×1080首屏密度及页面纵向溢出

输入：现有3031隔离fixture，1920×1080，未选股票、全部新闻，10条新闻。
预期（原契约场景5）：10+条新闻同时可见，各栏内部滚动，页面不被列表撑出纵向滚动。
实际：PM浏览器初始测量完整可见8条；第9条 bottom=1115.36，第10条 bottom=1203.63；新闻/催化pane bottom=1098.59，document.scrollHeight=1138，viewport=1080。D冻结VERSION也记录首屏仅6条，却将布局打勾。不同浏览器字号导致6/8差异，均未到10。
根因线索：pane的 max-height 减去固定header与64px，没有覆盖实际topline和页边距；新闻单行约89px，说明/重复事件标题占据额外空间。
修复：在允许CSS/新闻组件内压缩重复说明与行距，按实际工作区可用高度约束pane。保留可读字体、原题/中文翻译、来源/时间/关系，不靠浏览器缩放、不隐藏有效新闻、不降低验收阈值。密度测量必须计算视口与滚动容器的裁剪交集，初始scrollTop=0，不能把容器外行计为可见。

### 阻断2：1100–1279px详情移到屏外但未定位

输入：1200×900，选NVDA，再点击“示例（fixture）：NVDA 加速卡示例供货节奏提前”。
预期：同页看到新闻详情，无需猜测点击是否生效或手动寻找。
实际：aria-label已是新闻详情，但scrollY=0，详情top=1019.79 > viewport900。CSS在1100–1279已把详情放到下一行，shell却在width>=1100提前返回，不滚动到详情。
修复：使详情定位策略与真实布局断点一致；在1200px新闻/催化两条路径和390px复验，1920px不得无故滚动整个页面。不要增加路由或新的选中状态。

## 允许路径

- frontend/app/globals.css
- frontend/components/workspace-shell.tsx
- frontend/components/newsfeed.tsx（仅密度/文案，不改查询/分类/翻译逻辑）
- scripts/phase-c-workspace-probe.mjs（补以上两项有失败判别力的断言）
- frontend/package.json、frontend/package-lock.json（仅patch版本0.12.1）
- CHANGELOG.md
- 新目录 design-evidence/v0.12.1-candidate.1/**（父版v0.12.0-candidate.1，保留旧候选，不覆盖旧截图/清单）
- ignored smoke-evidence/phase-c-r2/**、.run/phase-c-r2/** 用于隔离测试与日志。

禁止修改PM状态框架/测试、Backend/API/Provider/数据库/凭证、治理文件或扩展Phase D。保持当前分支 codex/phase-c-workspace-r1；新基线为PM提交本返修包后的HEAD，先记录SHA与干净状态，禁止覆盖来源不明改动。

## 保留结论与非阻断项

- TickerDetail使用workspaceCatalysts与第三栏统一DIRECT/SYMPATHY规则符合PM契约，接受；不退回旧symbols包含即相关的逻辑。
- NVDA/LITE替代NVDA/INTC验证DIRECT/UNRELATED符合用例本意；真实库回放与实时Provider验证分开，前者不能写成后者。
- 开发文案残留与后端版本0.11.0只记录，不扩大返修范围或升级Backend。
- 一次意外真实Provider调用的D自报已记录。后续使用明确离线provider，不用空环境变量假设禁用凭证；禁止重启真实源。当前launcher给DeepL占位Key并不等于禁止网络调用，R2隔离测试必须明确阻止外部翻译请求（隔离启动助手内处理，不改生产代码/用户.env）。不要求重测真实Provider，不创建/重置凭证。

## 完成标准

同一隔离候选1920×1080：至少10条完整新闻、10只股票、真实存在时4条事件，page scrollHeight不超过viewport（允许1–2px舍入）；各栏有独立滚动。1200×900点击新闻/催化后详情可见。1440及390无横向溢出且链路保持；同时保留0/1/7与逐ticker过滤的原有效证据，受影响处定向补验。

运行状态测试、lint、tsc、隔离production build；冻结新候选与哈希。探针应在目标不达标时非零退出，而不只输出JSON。不得删除fixture标识或错误说明来凑密度。

仅本地提交，干净工作树交付，不push/merge/tag/release/deploy。回传“变更文件/验证结果/待审问题”，引用MNR-PHASE-C@R2和全部提交，说明R1→R2变化。回滚仅撤销R2提交，保留R1现场。完成后交PM独立复审，不自动执行下一任务。
