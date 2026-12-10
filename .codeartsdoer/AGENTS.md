## Engineering Context

```json
{
  "Language Context": [
    "Python"
  ]
}
```

## 硬约束（每次会话都会加载，改动前先读这一节）

1. **数字只引现场快照，不写死。** 源码行数、端点数量、自检项数、文档份数一律以
   `docs/metrics.json` 为准（由 `scripts/evidence.py --collect` 现场采集生成）。
   文档与提示词里的数字由 `scripts/scale_sync.py` 按结构锚点回灌，禁止手工同步——
   手工同步必然漂移，而口径漂移是这套交付物最容易被评委抓住的破绽。
2. **自检必须全绿才允许提交。** `python tests/test_smoke.py` 失败即停；
   新增功能必须同时新增断言，断言名不可重复（脚本尾部有 Counter 查重）。
3. **变异审计是自检的证明，不是自检的替代。** `scripts/mutation_audit.py` 在临时副本里
   注入真实业务缺陷，主工程只读；11 组缺陷必须全部让自检变红，基线不通过时检出率不采信。
4. **增量列必须登记。** 新增数据库字段要写进 `app/database/connection.py` 的
   `_ensure_columns()`，否则老库启动即报 `no such column`。
5. **日期运算只有一个入口。** 解析与比较统一走 `app/services/textutil.py` 的
   `safe_iso_date()`，写入口用 `is_iso_date()` 拒绝非法格式。
6. **一切外部依赖都要可降级。** 未配置大模型 → 规则引擎；未配置 Redis → 进程内缓存；
   未配置微信 AppID → 游客演示模式。降级必须写进界面，不能静默。
7. **界面禁止 Emoji。** 图标一律用 `app/templates/index.html` 里的内联 SVG sprite
   （Lucide 风格，stroke 1.7）；小程序端用 `scripts/gen_mp_icons.py` 生成的位图。
8. **本地开发地址固定 `127.0.0.1`，不要写成 `0.0.0.0`。** 后者是监听通配地址，
   贴进浏览器会「无法访问此页面」；局域网演示用 `start_lan.bat` / `start_lan.sh`。
9. **提示词单一数据源。** 主文档 `docs/codearts_prompts.md` 拆分出
   `codearts/prompts/` 下的独立文件，禁止双份手工维护；
   `scripts/codearts_tools.py split --check` 逐字比对，进阶用法见
   `docs/codearts_prompts_advanced.md`。
10. **未验证的东西不许写成已完成。** 边界项统一列在 `docs/metrics.json` 的
    `boundaries` 数组，并在材料里如实标注「已验证 / 待补齐」。
