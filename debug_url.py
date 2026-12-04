import pygetwindow as gw
import psutil
import ctypes
from ctypes import wintypes
import time
import logging

try:
    from pywinauto import Application as PyWinApp
except ImportError:
    PyWinApp = None
    print("Error: pywinauto not found!")

def get_browser_url(app_name, title, hwnd=None):
    if not PyWinApp: return "PyWinApp not found"
    
    lower_app = app_name.lower()
    lower_title = title.lower()
    
    is_browser = any(b in lower_app for b in ["chrome", "msedge", "firefox", "brave", "opera"])
    if not is_browser:
        is_browser = any(b in lower_title for b in ["google chrome", "microsoft edge", "firefox"])
    
    if not is_browser:
        return "Not identified as browser"

    try:
        if hwnd:
            print(f"Connecting via handle: {hwnd}")
            app = PyWinApp(backend='uia').connect(handle=hwnd, timeout=3)
            window = app.window(handle=hwnd)
        else:
            # Escape special characters in title for regex
            import re
            escaped_title = re.escape(title)
            print(f"Connecting via title: {title}")
            app = PyWinApp(backend='uia').connect(title_re=".*" + escaped_title + ".*", timeout=3)
            window = app.window(title_re=".*" + escaped_title + ".*")
        
        if "chrome" in lower_app or "chrome" in lower_title or "msedge" in lower_app or "edge" in lower_title:
            print("Searching for Edit controls...")
            edits = window.descendants(control_type="Edit")
            print(f"Found {len(edits)} edit controls.")
            
            for i, edit in enumerate(edits):
                try:
                    val = edit.get_value()
                    name = edit.element_info.name
                    print(f"  [{i}] Name: '{name}', Value: '{val}'")
                    if val and (val.startswith('http') or ('.' in val and '/' in val) or val.startswith('localhost')):
                        print(f"  >> Match found at index {i}!")
                        return val
                except: continue
            
            # Fallback titles
            for bar_title in ["Address and search bar", "Address bar", "Search or enter address", "Address"]:
                try:
                    address_bar = window.child_window(title=bar_title, control_type="Edit")
                    if address_bar.exists(): 
                        print(f"Found address bar via direct title: {bar_title}")
                        return address_bar.get_value()
                except: continue
            
    except Exception as e:
        import traceback
        return f"Extraction failed: {str(e)}\n{traceback.format_exc()}"
    return "Not found"

def test():
    print("Testing Window Detection...")
    print("Please switch to your Chrome window NOW! Waiting 5 seconds...")
    for i in range(5, 0, -1):
        print(f"{i}...")
        time.sleep(1)
        
    win = gw.getActiveWindow()
    if win:
        title = win.title
        print(f"Active Title: {title}")
        
        user32 = ctypes.windll.user32
        lpdw_process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(win._hWnd, ctypes.byref(lpdw_process_id))
        pid = lpdw_process_id.value
        
        try:
            proc = psutil.Process(pid)
            app_name = proc.name()
            print(f"App Name: {app_name}")
            
            url = get_browser_url(app_name, title, win._hWnd)
            print(f"Captured URL: {url}")
        except Exception as e:
            print(f"Process error: {e}")
    else:
        print("No active window found.")

if __name__ == "__main__":
    test()
