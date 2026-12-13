## Tasks

- [ ] 1. 出网归并 `net/` 包＋新增 `net/dialer.py`
  - [ ] 1.1 `HappyAsyncBackend(httpcore.AsyncNetworkBackend)`：connect_tcp 解析多地址交错竞速（250ms），胜者返回 AnyIOStream；`_open_socket` 可注入测试 seam；单地址直拨、全败抛既有异常族
  - [ ] 1.2 `HappySyncBackend(httpcore.SyncNetworkBackend)`：同步同构
  - [ ] 1.3 `HappyAsyncTransport/HappySyncTransport`：复刻 httpx 0.28 transport 的 pool 构造（直连/http/https 代理/socks 分支）＋注入 race 后端
- [ ] 2. `net/client.py`（原 `http_client.py` 迁入，旧路 shim）：build_async_client/build_sync_client 未显式传 transport 时默认 race transport（其余 kwargs 原样透传；trust_env 降级策略不变）
- [ ] 3. `ai_client.py`：`AsyncOpenAI/AsyncAnthropic` 构造传 `http_client=build_async_client()`
- [ ] 4. 测试 `tests/test_happy_dialer.py`
  - [ ] 4.1 四态钉：坏 v6 好约 v4（窗口内 v4 胜）/双族健康首选胜/全败异常族/单地址直拨
  - [ ] 4.2 代理形态 transport 构造不回退；build_* 默认注入且显式 transport 被尊重
  - [ ] 4.3 ai_client SDK 注入断言（fake SDK 抓 http_client kwargs）
- [ ] 5. 验证
  - [ ] 5.1 targeted：`pytest tests/test_happy_dialer.py tests/test_http_client_degrade.py tests/test_update_check.py tests/test_prompt_pack.py -q`＋ruff
  - [ ] 5.2 全量后端 pytest（DEV_DIR 真跑）
  - [ ] 5.3 `openspec validate c-happy-eyeballs-dialer --strict`＋`--specs` 全绿
