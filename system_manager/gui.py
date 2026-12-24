"""供货系统的 Windows 图形控制窗口。"""

from __future__ import annotations

import os
import subprocess
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from . import processes as svc


class Manager(tk.Tk):
    """通过按钮管理本机服务和演示库。"""

    def __init__(self):
        super().__init__()
        self.title("供货系统控制台")
        self.geometry("650x550")
        self.minsize(560, 470)
        self.services = {}
        self.busy = False
        self.demo = tk.BooleanVar(value=False)
        self.status = {}
        self.buttons = []
        self.protocol("WM_DELETE_WINDOW", self.close_window)
        self.build_ui()
        self.refresh()

    def build_ui(self):
        """构建服务、初始化和演示数据区域。"""
        frame = ttk.Frame(self, padding=20)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="供货系统控制台", font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        ttk.Label(frame, text="管理本机服务与演示数据").pack(anchor="w", pady=(0, 14))
        service = ttk.LabelFrame(frame, text="服务控制", padding=12)
        service.pack(fill="x")
        for row, (name, port) in enumerate((("业务服务", 9000), ("邮件服务", 9010))):
            ttk.Label(service, text=name, width=12).grid(row=row, column=0, sticky="w", pady=5)
            self.status[name] = ttk.Label(service, width=17)
            self.status[name].grid(row=row, column=1, sticky="w")
            self.button(service, "启动", lambda n=name: self.start(n)).grid(row=row, column=2, padx=4)
            self.button(service, "停止", lambda n=name: self.stop(n)).grid(row=row, column=3, padx=4)
        ttk.Checkbutton(service, text="业务服务使用演示库", variable=self.demo).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=5)
        self.button(service, "打开网页", lambda: webbrowser.open("http://127.0.0.1:9000/ui/")).grid(
            row=2, column=3, pady=5)
        tools = ttk.LabelFrame(frame, text="初始化与数据", padding=12)
        tools.pack(fill="x", pady=12)
        self.button(tools, "初始化环境", lambda: self.background(svc.bootstrap)).pack(side="left", padx=4)
        self.button(tools, "生成演示库", lambda: self.background(svc.generate_demo)).pack(side="left", padx=4)
        self.button(tools, "清理演示库", self.clear_demo).pack(side="left", padx=4)
        self.button(tools, "打开日志", self.open_logs).pack(side="left", padx=4)
        self.button(frame, "查看初始管理员令牌", self.show_token).pack(anchor="w", pady=(0, 10))
        self.output = tk.Text(frame, height=9, state="disabled", wrap="word")
        self.output.pack(fill="both", expand=True)
        self.log("控制台已就绪。服务停止仅作用于本窗口启动的进程。")

    def button(self, parent, text, command):
        """登记操作按钮，便于后台任务期间禁用。"""
        button = ttk.Button(parent, text=text, command=command)
        self.buttons.append(button)
        return button

    def log(self, message):
        """在窗口显示操作记录。"""
        self.output.configure(state="normal")
        self.output.insert("end", message + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def refresh(self):
        """定时更新进程与端口状态。"""
        for name, port in (("业务服务", 9000), ("邮件服务", 9010)):
            process = self.services.get(name)
            running = process is not None and process.poll() is None
            state = "运行中" if running else ("端口已占用" if svc.port_busy(port) else "已停止")
            self.status[name].configure(text=f"{state} · {port}")
        self.after(1500, self.refresh)

    def start(self, name):
        """启动服务，拒绝占用已有端口。"""
        if self.busy:
            return
        port = 9000 if name == "业务服务" else 9010
        if svc.port_busy(port) or (name in self.services and self.services[name].poll() is None):
            self.log(f"{name}已运行或端口已占用。")
            return
        try:
            self.services[name] = svc.start_service(name, self.demo.get() if name == "业务服务" else False)
            self.log(f"已提交{name}启动请求，请查看状态及日志。")
        except Exception as exc:
            messagebox.showerror("启动失败", str(exc))

    def stop(self, name):
        """停止由本窗口启动的服务。"""
        process = self.services.get(name)
        if process is not None:
            svc.stop_service(process)
            self.log(f"已停止{name}。")
        else:
            self.log(f"{name}不由本窗口管理。")

    def background(self, action):
        """在后台执行耗时操作，保持窗口可响应。"""
        if self.busy:
            return
        self.busy = True
        for button in self.buttons:
            button.configure(state="disabled")
        self.log("正在执行，请稍候。")

        def work():
            try:
                action()
                result = None
            except Exception as exc:
                result = str(exc)
            self.after(0, lambda: self.finish(result))

        threading.Thread(target=work, daemon=True).start()

    def finish(self, error):
        """恢复按钮并显示后台任务结果。"""
        self.busy = False
        for button in self.buttons:
            button.configure(state="normal")
        self.log(f"操作失败：{error}" if error else "操作完成。")
        if error:
            messagebox.showerror("操作失败", error)

    def clear_demo(self):
        """只删除固定位置的演示数据库。"""
        if not svc.DEMO.exists():
            self.log("演示库不存在。")
            return
        if any(p.poll() is None for p in self.services.values()) or svc.port_busy(9000):
            messagebox.showwarning("服务运行中", "请先停止业务服务再清理演示库。")
            return
        if messagebox.askyesno("清理演示库", "确定永久删除 data/demo_supply.db 吗？"):
            try:
                svc.DEMO.unlink()
                self.log("演示库已删除。")
            except OSError as exc:
                messagebox.showerror("清理失败", str(exc))

    def open_logs(self):
        """打开项目内的控制器日志目录。"""
        svc.LOGS.mkdir(parents=True, exist_ok=True)
        os.startfile(svc.LOGS)

    def show_token(self):
        """在本机窗口显示令牌，供首次创建管理员时复制。"""
        try:
            token = svc.admin_token()
        except RuntimeError as exc:
            messagebox.showerror("读取失败", str(exc))
            return
        dialog = tk.Toplevel(self)
        dialog.title("初始管理员令牌")
        dialog.transient(self)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="首次创建管理员时使用此令牌。").pack(anchor="w", pady=5)
        value = ttk.Entry(body, width=55)
        value.insert(0, token)
        value.configure(state="readonly")
        value.pack(fill="x", pady=5)

        def copy():
            self.clipboard_clear()
            self.clipboard_append(token)

        ttk.Button(body, text="复制令牌", command=copy).pack(anchor="e", pady=5)

    def close_window(self):
        """退出时提示并停止本窗口管理的服务。"""
        if self.busy:
            messagebox.showwarning("操作进行中", "请等待当前操作完成。")
            return
        active = [p for p in self.services.values() if p.poll() is None]
        if active and not messagebox.askyesno("退出控制台", "退出将停止本窗口启动的服务，是否继续？"):
            return
        for process in active:
            svc.stop_service(process)
        self.destroy()


def main():
    """启动图形控制台。"""
    Manager().mainloop()


if __name__ == "__main__":
    main()
