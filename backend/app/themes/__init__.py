"""Theme Thesis Engine（TTE0/TTE1）离线派生层。

本包**不**被 ``app.main`` / ``app.alerts`` / ``app.providers`` 引用：
TTE 不接生产入口，默认关闭，异常不影响原链（fail-open）。
"""
