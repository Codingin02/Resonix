// Resonix v7.1 - Native Win32 Launcher (zero console flash)

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>

#include <algorithm>
#include <string>
#include <vector>

static std::wstring get_base_dir() {
    std::wstring path(MAX_PATH, L'\0');
    for (;;) {
        DWORD n = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
        if (n == 0) return L".\\";
        if (n < path.size()) {
            path.resize(n);
            break;
        }
        path.resize(path.size() * 2);
    }
    size_t pos = path.find_last_of(L"\\/");
    if (pos == std::wstring::npos) return L".\\";
    return path.substr(0, pos + 1);
}

static bool file_exists(const std::wstring& p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return (a != INVALID_FILE_ATTRIBUTES) && ((a & FILE_ATTRIBUTE_DIRECTORY) == 0);
}

static std::wstring quote_arg(const std::wstring& a) {
    if (a.empty()) return L"\"\"";
    if (a.find_first_of(L" \t\"") == std::wstring::npos) return a;
    std::wstring out = L"\"";
    for (wchar_t ch : a) {
        if (ch == L'"') out += L"\\\"";
        else out += ch;
    }
    out += L"\"";
    return out;
}

static std::wstring find_python_in_reg(HKEY root, const std::wstring& exeName) {
    HKEY hCore = nullptr;
    if (RegOpenKeyExW(root, L"SOFTWARE\\Python\\PythonCore", 0, KEY_READ, &hCore) != ERROR_SUCCESS) {
        return L"";
    }
    std::vector<std::wstring> vers;
    DWORD idx = 0;
    wchar_t nameBuf[128];
    for (;;) {
        DWORD len = 128;
        if (RegEnumKeyExW(hCore, idx++, nameBuf, &len, nullptr, nullptr, nullptr, nullptr) != ERROR_SUCCESS) break;
        vers.emplace_back(nameBuf, len);
    }
    std::sort(vers.begin(), vers.end(), std::greater<std::wstring>());
    std::wstring found;
    for (const auto& v : vers) {
        std::wstring sub = v + L"\\InstallPath";
        HKEY hIp = nullptr;
        if (RegOpenKeyExW(hCore, sub.c_str(), 0, KEY_READ, &hIp) != ERROR_SUCCESS) continue;
        wchar_t dirBuf[MAX_PATH * 2];
        DWORD sz = sizeof(dirBuf);
        DWORD type = 0;
        if (RegQueryValueExW(hIp, nullptr, nullptr, &type, reinterpret_cast<BYTE*>(dirBuf), &sz) == ERROR_SUCCESS &&
            (type == REG_SZ || type == REG_EXPAND_SZ)) {
            std::wstring dir = dirBuf;
            if (!dir.empty() && dir.back() != L'\\' && dir.back() != L'/') dir += L'\\';
            std::wstring cand = dir + exeName;
            if (file_exists(cand)) {
                found = cand;
                RegCloseKey(hIp);
                break;
            }
        }
        RegCloseKey(hIp);
    }
    RegCloseKey(hCore);
    return found;
}

static std::wstring find_on_path(const std::wstring& exeName) {
    wchar_t buf[MAX_PATH * 2];
    DWORD n = SearchPathW(nullptr, exeName.c_str(), nullptr, MAX_PATH * 2, buf, nullptr);
    if (n > 0 && n < MAX_PATH * 2) return std::wstring(buf, n);
    return L"";
}

static std::wstring find_python(const std::wstring& baseDir, const std::wstring& exeName) {
    std::wstring bundled = baseDir + L"python\\" + exeName;
    if (file_exists(bundled)) return bundled;
    std::wstring def314 = L"C:\\Python314\\" + exeName;
    if (file_exists(def314)) return def314;
    std::wstring hkcu = find_python_in_reg(HKEY_CURRENT_USER, exeName);
    if (!hkcu.empty()) return hkcu;
    std::wstring hklm = find_python_in_reg(HKEY_LOCAL_MACHINE, exeName);
    if (!hklm.empty()) return hklm;
    std::wstring p = find_on_path(exeName);
    if (!p.empty()) return p;
    std::wstring fb = (exeName == L"pythonw.exe") ? L"pyw.exe" : L"py.exe";
    return find_on_path(fb);
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    std::wstring baseDir = get_base_dir();
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    bool cliMode = false;
    bool captureMode = false;
    std::vector<std::wstring> extraArgs;
    for (int i = 1; i < argc; ++i) {
        std::wstring a = argv[i];
        if (_wcsicmp(a.c_str(), L"--cli") == 0) cliMode = true;
        else {
            if (_wcsicmp(a.c_str(), L"--capture-tabs") == 0) captureMode = true;
            extraArgs.push_back(a);
        }
    }
    if (argv) LocalFree(argv);

    if (cliMode) {
        std::wstring py = find_python(baseDir, L"python.exe");
        if (py.empty()) {
            MessageBoxW(nullptr, L"Python 3 tidak ditemukan di komputer ini.", L"Resonix", MB_OK | MB_ICONERROR);
            return 1;
        }
        std::wstring script = baseDir + L"scripts\\resonix_cli.py";
        std::wstring params = quote_arg(script);
        HINSTANCE rc = ShellExecuteW(nullptr, L"open", py.c_str(), params.c_str(), baseDir.c_str(), SW_SHOWNORMAL);
        return (reinterpret_cast<INT_PTR>(rc) > 32) ? 0 : 1;
    }

    HANDLE hMutex = nullptr;
    if (!captureMode) {
        hMutex = CreateMutexW(nullptr, TRUE, L"Local\\ResonixLauncher_v71");
        if (hMutex && GetLastError() == ERROR_ALREADY_EXISTS) {
            HWND existing = FindWindowW(nullptr, L"Resonix");
            if (existing) {
                if (IsIconic(existing)) ShowWindow(existing, SW_RESTORE);
                SetForegroundWindow(existing);
            }
            CloseHandle(hMutex);
            return 0;
        }
    }

    std::wstring pyw = find_python(baseDir, L"pythonw.exe");
    if (pyw.empty()) {
        int dr = MessageBoxW(
            nullptr,
            L"Python 3 belum terpasang di komputer ini.\n\nApakah Anda ingin memasang Python 3.14 melalui winget sekarang?",
            L"Resonix - Komponen Diperlukan",
            MB_YESNO | MB_ICONWARNING);
        if (dr == IDYES) {
            ShellExecuteW(
                nullptr, L"open", L"cmd.exe",
                L"/k winget install --id Python.Python.3.14 -e --accept-package-agreements --accept-source-agreements",
                nullptr, SW_SHOWNORMAL);
        }
        if (hMutex) CloseHandle(hMutex);
        return 1;
    }

    std::wstring guiScript = baseDir + L"scripts\\resonix_studio.py";
    if (!file_exists(guiScript)) {
        guiScript = baseDir + L"scripts\\resonix_gui.py";
    }
    if (!file_exists(guiScript)) {
        std::wstring msg = L"File aplikasi tidak ditemukan:\n" + guiScript;
        MessageBoxW(nullptr, msg.c_str(), L"Resonix", MB_OK | MB_ICONERROR);
        if (hMutex) CloseHandle(hMutex);
        return 1;
    }

    std::wstring cmd = quote_arg(pyw) + L" " + quote_arg(guiScript);
    for (const auto& a : extraArgs) {
        cmd += L" " + quote_arg(a);
    }

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    BOOL ok = CreateProcessW(
        nullptr, cmd.data(), nullptr, nullptr, FALSE,
        CREATE_NO_WINDOW, nullptr, baseDir.c_str(), &si, &pi);
    if (!ok) {
        MessageBoxW(nullptr, L"Gagal menjalankan Resonix.", L"Resonix", MB_OK | MB_ICONERROR);
        if (hMutex) CloseHandle(hMutex);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (hMutex) CloseHandle(hMutex);
    return 0;
}
