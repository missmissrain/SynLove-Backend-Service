# businessRuntime 归档说明

本目录是「服务器版业务运行时」的脱敏快照，与 `personal-agent` 的同名实现已经分叉：

- 41 个同名文件中 21 个逐字节相同，20 个各自漂移；
- 线上部署实际运行的是 `personal-agent` + `backend-service/fleetService` 与模型服务，
  `businessRuntime` 不再被启动脚本引用。

## 约束

1. **禁止在本目录新增功能**；需要改业务运行时，只改 `personal-agent` 的对应实现。
2. 需要服务器侧能力时，通过 `personal-agent` 的 HTTP 接口调用，不在这里复制第二份。
3. 本目录只保留为历史参考；下一次发布窗口整体删除。
