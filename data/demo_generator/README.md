# 独立演示数据库生成器

以运行当天的上海日期为基准，生成截至昨天的 90 个完整自然日。固定随机种子使相同日期的结果可复现；订单数量、价格和库存流水有随机变化，并设置部分商品降价、采购报价下降和低库存场景。

在项目根目录、已安装项目依赖的虚拟环境中运行：

```powershell
.\.venv\Scripts\python.exe data\demo_generator\generate.py
```

默认生成 `data/demo_supply.db`。目标文件存在时会停止；需要再次生成时可指定新的项目内路径：

```powershell
.\.venv\Scripts\python.exe data\demo_generator\generate.py --db data/demo_supply_next.db
```

生成器独立初始化数据库，无需启动服务。它会校验库存流水与库存余额、订单分仓等数据。演示库不包含现有账号、会话或真实业务数据。

如需在系统中查看演示库，可在启动服务前临时设置 `SUPPLY_DATABASE_PATH` 为演示库路径。PowerShell 示例：

```powershell
$env:SUPPLY_DATABASE_PATH = "data/demo_supply.db"
.\.venv\Scripts\python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 9000
```

服务关闭后可用 `Remove-Item Env:SUPPLY_DATABASE_PATH` 清除当前终端的临时设置。演示库首次使用时需要创建管理员。
