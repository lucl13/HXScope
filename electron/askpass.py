"""OpenSSH password and host verification dialog."""

import sys
import tkinter as tk
from tkinter import messagebox, simpledialog

root = tk.Tk()
root.withdraw()
title = "HXScope • SSH"
prompt = sys.argv[1]
if "continue connecting" in prompt:
    answer = "yes" if messagebox.askyesno(title, prompt, default="no") else None
else:
    answer = simpledialog.askstring(title, prompt, show="*")
if answer is None:
    sys.exit(1)
sys.stdout.buffer.write(answer.encode("utf-8") + b"\n")
