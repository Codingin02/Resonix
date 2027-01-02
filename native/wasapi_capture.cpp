// Resonix v7.0 - Native C++20 Zero-GC WASAPI Loopback Capture Engine
// Supports:
//   - Windows Pro Audio MMCSS real-time thread priority (AvSetMmThreadCharacteristicsW)
//   - System render endpoint loopback (IEEE Float32 & PCM 16/24/32, stereo or discrete 4ch Quad)
//   - Windows 11 per-app process loopback via ActivateAudioInterfaceAsync("VAD\\Process_Loopback")
//   - Active audio session enumeration + UTF-8 JSON telemetry on stderr
//   - Raw little-endian float32 PCM stream on binary stdout

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>
#include <audiopolicy.h>
#include <endpointvolume.h>
#include <avrt.h>
#include <mmsystem.h>
#include <tlhelp32.h>
#include <propidl.h>
#include <fcntl.h>
#include <io.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// Inline GUID constants so linking works across all MinGW64 versions
static const GUID RX_CLSID_MMDeviceEnumerator = {
    0xBCDE0395, 0xE52F, 0x467C, {0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E}
};
static const GUID RX_IID_IMMDeviceEnumerator = {
    0xA95664D2, 0x9614, 0x4F35, {0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6}
};
static const GUID RX_IID_IAudioClient = {
    0x1CB9AD4C, 0xDBFA, 0x4C32, {0xB1, 0x78, 0xC2, 0xF5, 0x68, 0xA7, 0x03, 0xB2}
};
static const GUID RX_IID_IAudioCaptureClient = {
    0xC8ADBD64, 0xE71E, 0x48A0, {0xA4, 0xDE, 0x18, 0x5C, 0x39, 0x5C, 0xD3, 0x17}
};
static const GUID RX_IID_IAudioSessionManager2 = {
    0x77AA99A0, 0x1BD6, 0x484F, {0x8B, 0xC7, 0x2C, 0x65, 0x4C, 0x9A, 0x9B, 0x6F}
};
static const GUID RX_IID_IAudioSessionControl2 = {
    0xBFB7FF88, 0x7239, 0x4FC9, {0x8F, 0xA2, 0x07, 0xC9, 0x50, 0xBE, 0x9C, 0x6D}
};
static const GUID RX_IID_IAudioMeterInformation = {
    0xC02216F6, 0x8C67, 0x4B5B, {0x9D, 0x00, 0xD0, 0x08, 0xE7, 0x3E, 0x00, 0x64}
};
static const GUID RX_IID_IActivateCompletion = {
    0x41D949AB, 0x9862, 0x444A, {0x80, 0xF6, 0xC2, 0x61, 0x33, 0x4D, 0xA5, 0xEB}
};
static const GUID RX_IID_IAgileObject = {
    0x94EA2B94, 0xE9CC, 0x49E0, {0xC0, 0xFF, 0xEE, 0x64, 0xCA, 0x8F, 0x5B, 0x90}
};
static const GUID RX_SUBTYPE_IEEE_FLOAT = {
    0x00000003, 0x0000, 0x0010, {0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71}
};
static const GUID RX_SUBTYPE_PCM = {
    0x00000001, 0x0000, 0x0010, {0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71}
};
static const PROPERTYKEY RX_PKEY_Device_FriendlyName = {
    {0xA45C254E, 0xDF1C, 0x4EFD, {0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0}}, 14
};

static constexpr int RX_EXIT_DEVICE_CHANGED = 42;
static constexpr HRESULT RX_AUDCLNT_E_DEVICE_INVALIDATED = static_cast<HRESULT>(0x88890004L);
static constexpr DWORD RX_SPEAKER_FL = 0x1;
static constexpr DWORD RX_SPEAKER_FR = 0x2;
static constexpr DWORD RX_SPEAKER_FC = 0x4;
static constexpr DWORD RX_SPEAKER_LFE = 0x8;
static constexpr DWORD RX_SPEAKER_BL = 0x10;
static constexpr DWORD RX_SPEAKER_BR = 0x20;
static constexpr DWORD RX_SPEAKER_FLOC = 0x40;
static constexpr DWORD RX_SPEAKER_FROC = 0x80;
static constexpr DWORD RX_SPEAKER_BC = 0x100;
static constexpr DWORD RX_SPEAKER_SL = 0x200;
static constexpr DWORD RX_SPEAKER_SR = 0x400;

#ifndef WAVE_FORMAT_EXTENSIBLE
static constexpr WORD RX_WAVE_FORMAT_EXTENSIBLE = 0xFFFE;
#else
static constexpr WORD RX_WAVE_FORMAT_EXTENSIBLE = WAVE_FORMAT_EXTENSIBLE;
#endif

// Windows 11 Process Loopback ABI structs (no audioclientactivationparams.h required)
struct RX_PROCESS_LOOPBACK_PARAMS {
    DWORD TargetProcessId;
    int ProcessLoopbackMode; // 0 = INCLUDE_TARGET_PROCESS_TREE
};

struct RX_ACTIVATION_PARAMS {
    int ActivationType; // 1 = AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    RX_PROCESS_LOOPBACK_PARAMS ProcessLoopbackParams;
};

struct IRxAudioMeterInformation : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE GetPeakValue(float* pfPeak) = 0;
};

struct IRxActivateAsyncOp : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE GetActivateResult(HRESULT* activateResult, IUnknown** activatedInterface) = 0;
};

struct IRxActivateCompletionHandler : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE ActivateCompleted(IRxActivateAsyncOp* activateOperation) = 0;
};

typedef HRESULT(WINAPI* PFN_ActivateAudioInterfaceAsync)(
    LPCWSTR deviceInterfacePath,
    REFIID riid,
    PROPVARIANT* activationParams,
    IRxActivateCompletionHandler* completionHandler,
    IRxActivateAsyncOp** activationOperation);

class LoopbackCompletionHandler final : public IRxActivateCompletionHandler {
public:
    HANDLE hDone = nullptr;
    HRESULT resultHr = E_FAIL;
    IUnknown* resultObj = nullptr;

    LoopbackCompletionHandler() : refCount_(1) {
        hDone = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    }

    ~LoopbackCompletionHandler() {
        if (resultObj) {
            resultObj->Release();
            resultObj = nullptr;
        }
        if (hDone) {
            CloseHandle(hDone);
            hDone = nullptr;
        }
    }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, RX_IID_IActivateCompletion) || IsEqualIID(riid, RX_IID_IAgileObject)) {
            *ppv = static_cast<IRxActivateCompletionHandler*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override {
        return ++refCount_;
    }

    ULONG STDMETHODCALLTYPE Release() override {
        ULONG r = --refCount_;
        if (r == 0) delete this;
        return r;
    }

    HRESULT STDMETHODCALLTYPE ActivateCompleted(IRxActivateAsyncOp* op) override {
        if (op) {
            IUnknown* iface = nullptr;
            HRESULT hr = E_FAIL;
            if (SUCCEEDED(op->GetActivateResult(&hr, &iface))) {
                resultHr = hr;
                resultObj = iface;
            }
        }
        if (hDone) SetEvent(hDone);
        return S_OK;
    }

private:
    std::atomic<ULONG> refCount_;
};

static std::string wide_to_utf8(const wchar_t* ws) {
    if (!ws || !ws[0]) return "";
    int needed = WideCharToMultiByte(CP_UTF8, 0, ws, -1, nullptr, 0, nullptr, nullptr);
    if (needed <= 1) return "";
    std::string out(needed - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, ws, -1, out.data(), needed, nullptr, nullptr);
    return out;
}

static std::string to_lower_ascii(std::string s) {
    for (char& c : s) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c + 32);
    }
    return s;
}

static std::string strip_exe_ext(std::string name) {
    if (name.size() > 4) {
        std::string tail = to_lower_ascii(name.substr(name.size() - 4));
        if (tail == ".exe") name.resize(name.size() - 4);
    }
    return name;
}

static std::string escape_json(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"':  out += "\\\""; break;
            case '\r': case '\n': case '\t': out += ' '; break;
            default:
                if (c < 0x20) out += ' ';
                else out += static_cast<char>(c);
                break;
        }
    }
    return out;
}

static void write_stderr_line(const std::string& line) {
    std::fwrite(line.data(), 1, line.size(), stderr);
    std::fputc('\n', stderr);
    std::fflush(stderr);
}

static bool write_all_handle(HANDLE h, const void* data, DWORD total) {
    const uint8_t* ptr = static_cast<const uint8_t*>(data);
    DWORD sent = 0;
    while (sent < total) {
        DWORD chunk = 0;
        if (!WriteFile(h, ptr + sent, total - sent, &chunk, nullptr) || chunk == 0) {
            return false;
        }
        sent += chunk;
    }
    return true;
}

static std::string get_device_id(IMMDevice* dev) {
    if (!dev) return "";
    LPWSTR wid = nullptr;
    if (FAILED(dev->GetId(&wid)) || !wid) return "";
    std::string out = wide_to_utf8(wid);
    CoTaskMemFree(wid);
    return out;
}

static std::string get_friendly_name(IMMDevice* dev) {
    if (!dev) return "Default Audio";
    IPropertyStore* store = nullptr;
    if (FAILED(dev->OpenPropertyStore(STGM_READ, &store)) || !store) return "Default Audio";
    PROPVARIANT pv;
    PropVariantInit(&pv);
    std::string result = "Default Audio";
    if (SUCCEEDED(store->GetValue(RX_PKEY_Device_FriendlyName, &pv))) {
        if (pv.vt == VT_LPWSTR && pv.pwszVal) {
            std::string n = wide_to_utf8(pv.pwszVal);
            if (!n.empty()) result = n;
        }
        PropVariantClear(&pv);
    }
    store->Release();
    return result;
}

static inline float read_sample(const uint8_t* frame, int ch, bool isFloat, int bps) {
    const uint8_t* p = frame + ch * bps;
    if (isFloat && bps == 4) {
        float v = 0.0f;
        std::memcpy(&v, p, 4);
        return v;
    }
    if (!isFloat && bps == 2) {
        int16_t s = 0;
        std::memcpy(&s, p, 2);
        return static_cast<float>(s) * (1.0f / 32768.0f);
    }
    if (!isFloat && bps == 3) {
        int32_t s = (static_cast<int32_t>(p[0]) << 8)
                  | (static_cast<int32_t>(p[1]) << 16)
                  | (static_cast<int32_t>(p[2]) << 24);
        return static_cast<float>(s >> 8) * (1.0f / 8388608.0f);
    }
    if (!isFloat && bps == 4) {
        int32_t s = 0;
        std::memcpy(&s, p, 4);
        return static_cast<float>(s) * (1.0f / 2147483648.0f);
    }
    return 0.0f;
}

struct ChannelMap {
    int fl = -1, fr = -1, fc = -1, lfe = -1;
    int bl = -1, br = -1, bc = -1, sl = -1, sr = -1;
};

static ChannelMap resolve_channel_indices(int channels, uint32_t mask) {
    ChannelMap m;
    if (mask != 0) {
        int pos = 0;
        const uint32_t flags[] = {
            RX_SPEAKER_FL, RX_SPEAKER_FR, RX_SPEAKER_FC, RX_SPEAKER_LFE,
            RX_SPEAKER_BL, RX_SPEAKER_BR, RX_SPEAKER_FLOC, RX_SPEAKER_FROC,
            RX_SPEAKER_BC, RX_SPEAKER_SL, RX_SPEAKER_SR
        };
        for (uint32_t fl : flags) {
            if ((mask & fl) != 0 && pos < channels) {
                if (fl == RX_SPEAKER_FL) m.fl = pos;
                else if (fl == RX_SPEAKER_FR) m.fr = pos;
                else if (fl == RX_SPEAKER_FC) m.fc = pos;
                else if (fl == RX_SPEAKER_LFE) m.lfe = pos;
                else if (fl == RX_SPEAKER_BL) m.bl = pos;
                else if (fl == RX_SPEAKER_BR) m.br = pos;
                else if (fl == RX_SPEAKER_BC) m.bc = pos;
                else if (fl == RX_SPEAKER_SL) m.sl = pos;
                else if (fl == RX_SPEAKER_SR) m.sr = pos;
                pos++;
            }
        }
    } else if (channels >= 4) {
        m.fl = 0;
        m.fr = 1;
        if (channels == 4) {
            m.bl = 2;
            m.br = 3;
        } else if (channels >= 6) {
            m.fc = 2;
            m.lfe = 3;
            m.bl = 4;
            m.br = 5;
            if (channels >= 8) {
                m.sl = 6;
                m.sr = 7;
            }
        }
    } else {
        m.fl = 0;
        m.fr = channels >= 2 ? 1 : 0;
    }
    return m;
}

struct EnumTitleCtx {
    std::unordered_map<DWORD, std::string> titles;
};

static BOOL CALLBACK enum_windows_cb(HWND hwnd, LPARAM lp) {
    if (!IsWindowVisible(hwnd)) return TRUE;
    int len = GetWindowTextLengthW(hwnd);
    if (len <= 0 || len > 512) return TRUE;
    std::wstring wbuf(static_cast<size_t>(len) + 1, L'\0');
    int got = GetWindowTextW(hwnd, wbuf.data(), len + 1);
    if (got <= 0) return TRUE;
    wbuf.resize(static_cast<size_t>(got));
    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid == 0) return TRUE;
    std::string utf8 = wide_to_utf8(wbuf.c_str());
    if (utf8.empty()) return TRUE;
    auto* ctx = reinterpret_cast<EnumTitleCtx*>(lp);
    auto it = ctx->titles.find(pid);
    if (it == ctx->titles.end() || utf8.size() > it->second.size()) {
        ctx->titles[pid] = std::move(utf8);
    }
    return TRUE;
}

static void build_process_maps(
    std::unordered_map<DWORD, DWORD>& parentMap,
    std::unordered_map<DWORD, std::string>& nameMap) {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return;
    PROCESSENTRY32W pe{};
    pe.dwSize = sizeof(pe);
    if (Process32FirstW(snap, &pe)) {
        do {
            parentMap[pe.th32ProcessID] = pe.th32ParentProcessID;
            nameMap[pe.th32ProcessID] = strip_exe_ext(wide_to_utf8(pe.szExeFile));
        } while (Process32NextW(snap, &pe));
    }
    CloseHandle(snap);
}

static DWORD resolve_same_name_root(
    DWORD pid,
    const std::string& procLow,
    const std::unordered_map<DWORD, DWORD>& parentMap,
    const std::unordered_map<DWORD, std::string>& nameMap) {
    DWORD cur = pid;
    std::unordered_set<DWORD> seen;
    while (seen.insert(cur).second) {
        auto pit = parentMap.find(cur);
        if (pit == parentMap.end() || pit->second == 0 || pit->second == cur) break;
        DWORD ppid = pit->second;
        auto nit = nameMap.find(ppid);
        if (nit == nameMap.end()) break;
        if (to_lower_ascii(nit->second) != procLow) break;
        cur = ppid;
    }
    return cur;
}

static bool is_descendant_or_self(
    DWORD pid,
    DWORD rootPid,
    const std::unordered_map<DWORD, DWORD>& parentMap) {
    DWORD cur = pid;
    std::unordered_set<DWORD> seen;
    while (seen.insert(cur).second) {
        if (cur == rootPid) return true;
        auto pit = parentMap.find(cur);
        if (pit == parentMap.end() || pit->second == 0 || pit->second == cur) break;
        cur = pit->second;
    }
    return false;
}

struct SessionEntry {
    DWORD pid = 0;
    std::string proc;
    std::string title;
    bool active = false;
    float peak = 0.0f;
};

static void emit_sessions(IMMDevice* device, DWORD selfPid) {
    if (!device) return;
    IAudioSessionManager2* mgr = nullptr;
    if (FAILED(device->Activate(RX_IID_IAudioSessionManager2, CLSCTX_ALL, nullptr, reinterpret_cast<void**>(&mgr))) || !mgr) {
        return;
    }
    IAudioSessionEnumerator* se = nullptr;
    if (FAILED(mgr->GetSessionEnumerator(&se)) || !se) {
        mgr->Release();
        return;
    }
    int count = 0;
    if (FAILED(se->GetCount(&count)) || count <= 0) {
        write_stderr_line("{\"type\":\"sessions\",\"apps\":[]}");
        se->Release();
        mgr->Release();
        return;
    }

    std::unordered_map<DWORD, DWORD> parentMap;
    std::unordered_map<DWORD, std::string> nameMap;
    build_process_maps(parentMap, nameMap);

    EnumTitleCtx tctx;
    EnumWindows(enum_windows_cb, reinterpret_cast<LPARAM>(&tctx));

    std::unordered_map<std::string, SessionEntry> grouped;
    std::unordered_map<std::string, std::string> bestTitleByProc;
    std::unordered_map<DWORD, std::string> titleCache;

    for (int i = 0; i < count; ++i) {
        IAudioSessionControl* ctrl = nullptr;
        if (FAILED(se->GetSession(i, &ctrl)) || !ctrl) continue;

        IAudioSessionControl2* c2 = nullptr;
        if (SUCCEEDED(ctrl->QueryInterface(RX_IID_IAudioSessionControl2, reinterpret_cast<void**>(&c2))) && c2) {
            DWORD pid = 0;
            if (SUCCEEDED(c2->GetProcessId(&pid)) && pid != 0 && pid != selfPid) {
                auto nit = nameMap.find(pid);
                if (nit != nameMap.end() && !nit->second.empty()) {
                    const std::string& procName = nit->second;
                    std::string procLow = to_lower_ascii(procName);
                    if (procLow != "idle" && procLow != "wasapi_capture") {
                        AudioSessionState st = AudioSessionStateInactive;
                        ctrl->GetState(&st);
                        float peak = 0.0f;
                        IRxAudioMeterInformation* meter = nullptr;
                        if (SUCCEEDED(ctrl->QueryInterface(RX_IID_IAudioMeterInformation, reinterpret_cast<void**>(&meter))) && meter) {
                            meter->GetPeakValue(&peak);
                            meter->Release();
                        }
                        bool active = (st == AudioSessionStateActive || peak > 0.0005f);
                        DWORD rootPid = resolve_same_name_root(pid, procLow, parentMap, nameMap);

                        std::string title;
                        auto tr = tctx.titles.find(rootPid);
                        if (tr != tctx.titles.end()) title = tr->second;
                        if (title.empty()) {
                            auto tp = tctx.titles.find(pid);
                            if (tp != tctx.titles.end()) title = tp->second;
                        }
                        if (title.empty()) {
                            auto tc = titleCache.find(rootPid);
                            if (tc != titleCache.end()) {
                                title = tc->second;
                            } else {
                                std::string found;
                                for (const auto& kv : tctx.titles) {
                                    auto pnm = nameMap.find(kv.first);
                                    if (pnm == nameMap.end()) continue;
                                    if (to_lower_ascii(pnm->second) != procLow) continue;
                                    bool desc = is_descendant_or_self(kv.first, rootPid, parentMap);
                                    if (desc || found.empty()) {
                                        if (kv.second.size() > found.size() || desc) {
                                            found = kv.second;
                                        }
                                    }
                                }
                                titleCache[rootPid] = found;
                                title = found;
                            }
                        }

                        if (!title.empty()) {
                            auto& bt = bestTitleByProc[procLow];
                            if (title.size() > bt.size()) bt = title;
                        }

                        std::string key = std::to_string(rootPid) + ":" + procLow;
                        auto it = grouped.find(key);
                        if (it != grouped.end()) {
                            if (peak > it->second.peak) it->second.peak = peak;
                            if (active) it->second.active = true;
                            if (title.size() > it->second.title.size()) it->second.title = title;
                        } else {
                            SessionEntry e;
                            e.pid = rootPid;
                            e.proc = procName;
                            e.title = title;
                            e.active = active;
                            e.peak = peak;
                            grouped.emplace(std::move(key), std::move(e));
                        }
                    }
                }
            }
            c2->Release();
        }
        ctrl->Release();
    }

    se->Release();
    mgr->Release();

    std::string json = "{\"type\":\"sessions\",\"apps\":[";
    bool first = true;
    for (const auto& kv : grouped) {
        if (!first) json += ',';
        first = false;
        const SessionEntry& e = kv.second;
        std::string t = e.title;
        if (t.empty()) {
            auto bt = bestTitleByProc.find(to_lower_ascii(e.proc));
            if (bt != bestTitleByProc.end()) t = bt->second;
        }
        double rPeak = std::round(static_cast<double>(e.peak) * 1000.0) / 1000.0;
        char peakBuf[32];
        std::snprintf(peakBuf, sizeof(peakBuf), "%.3f", rPeak);
        json += "{\"pid\":" + std::to_string(e.pid)
              + ",\"proc\":\"" + escape_json(e.proc)
              + "\",\"title\":\"" + escape_json(t)
              + "\",\"active\":" + (e.active ? "true" : "false")
              + ",\"peak\":" + peakBuf + "}";
    }
    json += "]}";
    write_stderr_line(json);
}

static bool is_process_alive(DWORD pid) {
    HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!h) return false;
    DWORD code = 0;
    bool ok = GetExitCodeProcess(h, &code) && (code == STILL_ACTIVE);
    CloseHandle(h);
    return ok;
}

int main(int argc, char** argv) {
    // CRITICAL: prevent CRLF text translation on binary float32 PCM stdout
    _setmode(_fileno(stdout), _O_BINARY);

    DWORD targetPid = 0;
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::strcmp(argv[i], "--pid") == 0) {
            unsigned long v = std::strtoul(argv[i + 1], nullptr, 10);
            if (v > 0) targetPid = static_cast<DWORD>(v);
        }
    }
    DWORD selfPid = GetCurrentProcessId();

    HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (FAILED(hr) && hr != RPC_E_CHANGED_MODE) {
        write_stderr_line("{\"error\":\"CoInitializeEx failed\"}");
        return 1;
    }

    // Real-time Windows Pro Audio thread priority (zero GC pause + MMCSS scheduling)
    DWORD mmcssIdx = 0;
    HANDLE hMmcss = AvSetMmThreadCharacteristicsW(L"Pro Audio", &mmcssIdx);
    MMRESULT tr = timeBeginPeriod(1);
    bool timerSet = (tr == TIMERR_NOERROR);

    IMMDeviceEnumerator* enumerator = nullptr;
    IMMDevice* device = nullptr;
    IAudioClient* audioClient = nullptr;
    IAudioCaptureClient* captureClient = nullptr;
    WAVEFORMATEX* pMixFormat = nullptr;
    int exitCode = 1;

    do {
        hr = CoCreateInstance(
            RX_CLSID_MMDeviceEnumerator, nullptr, CLSCTX_ALL,
            RX_IID_IMMDeviceEnumerator, reinterpret_cast<void**>(&enumerator));
        if (FAILED(hr) || !enumerator) {
            write_stderr_line("{\"error\":\"MMDeviceEnumerator failed\"}");
            break;
        }

        hr = enumerator->GetDefaultAudioEndpoint(eRender, eConsole, &device);
        if (FAILED(hr) || !device) {
            write_stderr_line("{\"error\":\"No default render endpoint\"}");
            break;
        }

        std::string initialId = get_device_id(device);
        std::string deviceName = get_friendly_name(device);

        IAudioClient* devClient = nullptr;
        hr = device->Activate(RX_IID_IAudioClient, CLSCTX_ALL, nullptr, reinterpret_cast<void**>(&devClient));
        if (FAILED(hr) || !devClient) {
            write_stderr_line("{\"error\":\"Activate IAudioClient failed\"}");
            break;
        }

        hr = devClient->GetMixFormat(&pMixFormat);
        if (FAILED(hr) || !pMixFormat) {
            devClient->Release();
            write_stderr_line("{\"error\":\"GetMixFormat failed\"}");
            break;
        }

        WORD formatTag = pMixFormat->wFormatTag;
        WORD channels = pMixFormat->nChannels;
        DWORD sampleRate = pMixFormat->nSamplesPerSec;
        WORD blockAlign = pMixFormat->nBlockAlign;
        WORD bitsPerSample = pMixFormat->wBitsPerSample;
        uint32_t channelMask = 0;

        bool isFloat = (formatTag == WAVE_FORMAT_IEEE_FLOAT);
        bool isPcm = (formatTag == WAVE_FORMAT_PCM);
        if (formatTag == RX_WAVE_FORMAT_EXTENSIBLE && pMixFormat->cbSize >= 22) {
            const uint8_t* raw = reinterpret_cast<const uint8_t*>(pMixFormat);
            std::memcpy(&channelMask, raw + 20, 4);
            GUID sub{};
            std::memcpy(&sub, raw + 24, 16);
            if (IsEqualGUID(sub, RX_SUBTYPE_IEEE_FLOAT)) { isFloat = true; isPcm = false; }
            else if (IsEqualGUID(sub, RX_SUBTYPE_PCM)) { isPcm = true; isFloat = false; }
        }

        if (!isFloat && !isPcm) {
            devClient->Release();
            write_stderr_line("{\"error\":\"Unsupported mix format\"}");
            break;
        }

        ChannelMap cmap{};
        int outChannels = 2;

        if (targetPid > 0) {
            devClient->Release();
            devClient = nullptr;

            HMODULE hMm = GetModuleHandleW(L"mmdevapi.dll");
            if (!hMm) hMm = LoadLibraryW(L"mmdevapi.dll");
            auto pActivate = hMm ? reinterpret_cast<PFN_ActivateAudioInterfaceAsync>(
                reinterpret_cast<void*>(GetProcAddress(hMm, "ActivateAudioInterfaceAsync"))) : nullptr;
            if (!pActivate) {
                write_stderr_line("{\"error\":\"ActivateAudioInterfaceAsync unavailable\"}");
                exitCode = 2;
                break;
            }

            RX_ACTIVATION_PARAMS ap{};
            ap.ActivationType = 1; // PROCESS_LOOPBACK
            ap.ProcessLoopbackParams.TargetProcessId = targetPid;
            ap.ProcessLoopbackParams.ProcessLoopbackMode = 0; // INCLUDE_TARGET_PROCESS_TREE

            PROPVARIANT pv{};
            pv.vt = VT_BLOB;
            pv.blob.cbSize = sizeof(ap);
            pv.blob.pBlobData = reinterpret_cast<BYTE*>(&ap);

            auto* handler = new LoopbackCompletionHandler();
            IRxActivateAsyncOp* op = nullptr;
            hr = pActivate(L"VAD\\Process_Loopback", RX_IID_IAudioClient, &pv, handler, &op);
            bool waited = SUCCEEDED(hr) && (WaitForSingleObject(handler->hDone, 3000) == WAIT_OBJECT_0);
            HRESULT actHr = handler->resultHr;
            IUnknown* actObj = handler->resultObj;
            if (actObj) actObj->AddRef();
            if (op) op->Release();
            handler->Release();

            if (!waited || FAILED(actHr) || !actObj) {
                write_stderr_line("{\"error\":\"Process loopback failed\",\"pid\":" + std::to_string(targetPid) + "}");
                if (actObj) actObj->Release();
                exitCode = 2;
                break;
            }
            hr = actObj->QueryInterface(RX_IID_IAudioClient, reinterpret_cast<void**>(&audioClient));
            actObj->Release();
            if (FAILED(hr) || !audioClient) {
                write_stderr_line("{\"error\":\"Process loopback QI failed\"}");
                exitCode = 2;
                break;
            }

            WAVEFORMATEX wfx{};
            wfx.wFormatTag = WAVE_FORMAT_IEEE_FLOAT;
            wfx.nChannels = 2;
            wfx.nSamplesPerSec = sampleRate;
            wfx.wBitsPerSample = 32;
            wfx.nBlockAlign = 8;
            wfx.nAvgBytesPerSec = sampleRate * 8;
            wfx.cbSize = 0;

            hr = audioClient->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, &wfx, nullptr);
            if (FAILED(hr)) {
                write_stderr_line("{\"error\":\"Process loopback Initialize failed\"}");
                exitCode = 2;
                break;
            }

            channels = 2;
            blockAlign = 8;
            bitsPerSample = 32;
            isFloat = true;
            isPcm = false;
            cmap.fl = 0;
            cmap.fr = 1;
            outChannels = 2;
        } else {
            audioClient = devClient;
            cmap = resolve_channel_indices(channels, channelMask);
            bool hasRear = (channels >= 4) && (cmap.bl >= 0 || cmap.sl >= 0 || cmap.bc >= 0);
            outChannels = hasRear ? 4 : 2;

            hr = audioClient->Initialize(AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, pMixFormat, nullptr);
            if (FAILED(hr)) {
                write_stderr_line("{\"error\":\"IAudioClient.Initialize failed\"}");
                break;
            }
        }

        hr = audioClient->GetService(RX_IID_IAudioCaptureClient, reinterpret_cast<void**>(&captureClient));
        if (FAILED(hr) || !captureClient) {
            write_stderr_line("{\"error\":\"GetService IAudioCaptureClient failed\"}");
            break;
        }

        hr = audioClient->Start();
        if (FAILED(hr)) {
            write_stderr_line("{\"error\":\"IAudioClient.Start failed\"}");
            break;
        }

        write_stderr_line(
            "{\"device\":\"" + escape_json(deviceName)
            + "\",\"sampleRate\":" + std::to_string(sampleRate)
            + ",\"channels\":" + std::to_string(outChannels)
            + ",\"sourceChannels\":" + std::to_string(channels)
            + ",\"bitsPerSample\":32,\"format\":\"f32\",\"focusPid\":" + std::to_string(targetPid)
            + ",\"backend\":\"cpp20-mmcss\"}"
        );
        emit_sessions(device, selfPid);

        HANDLE hOut = GetStdHandle(STD_OUTPUT_HANDLE);
        std::vector<float> outBuf(4096u * static_cast<size_t>(outChannels), 0.0f);
        size_t silenceFrames = std::max<size_t>(1, sampleRate / 100);
        std::vector<float> silenceBuf(silenceFrames * static_cast<size_t>(outChannels), 0.0f);
        DWORD silenceBytes = static_cast<DWORD>(silenceBuf.size() * sizeof(float));

        LARGE_INTEGER freq{}, lastAudio{}, now{};
        QueryPerformanceFrequency(&freq);
        int64_t ticksPerMs = std::max<int64_t>(1, freq.QuadPart / 1000);
        QueryPerformanceCounter(&lastAudio);
        ULONGLONG lastCheckTick = GetTickCount64();
        int bps = bitsPerSample / 8;

        exitCode = 0;
        while (true) {
            ULONGLONG nowMs = GetTickCount64();
            if (nowMs - lastCheckTick >= 1500) {
                lastCheckTick = nowMs;
                if (targetPid > 0 && !is_process_alive(targetPid)) {
                    exitCode = RX_EXIT_DEVICE_CHANGED;
                    break;
                }
                IMMDevice* curDev = nullptr;
                if (SUCCEEDED(enumerator->GetDefaultAudioEndpoint(eRender, eConsole, &curDev)) && curDev) {
                    std::string curId = get_device_id(curDev);
                    curDev->Release();
                    if (!curId.empty() && curId != initialId) {
                        exitCode = RX_EXIT_DEVICE_CHANGED;
                        break;
                    }
                }
                emit_sessions(device, selfPid);
            }

            UINT32 packetFrames = 0;
            hr = captureClient->GetNextPacketSize(&packetFrames);
            if (hr == RX_AUDCLNT_E_DEVICE_INVALIDATED) { exitCode = RX_EXIT_DEVICE_CHANGED; break; }
            if (FAILED(hr)) { exitCode = 1; break; }

            if (packetFrames == 0) {
                QueryPerformanceCounter(&now);
                if (now.QuadPart - lastAudio.QuadPart >= ticksPerMs * 25) {
                    if (!write_all_handle(hOut, silenceBuf.data(), silenceBytes)) {
                        exitCode = 0;
                        break;
                    }
                    int64_t nextTick = lastAudio.QuadPart + ticksPerMs * 10;
                    int64_t floorTick = now.QuadPart - ticksPerMs * 15;
                    lastAudio.QuadPart = (nextTick < floorTick) ? floorTick : nextTick;
                }
                Sleep(2);
                continue;
            }

            bool pipeBroken = false;
            while (packetFrames > 0) {
                BYTE* pData = nullptr;
                UINT32 numFrames = 0;
                DWORD flags = 0;
                UINT64 devPos = 0, qpcPos = 0;

                hr = captureClient->GetBuffer(&pData, &numFrames, &flags, &devPos, &qpcPos);
                if (hr == RX_AUDCLNT_E_DEVICE_INVALIDATED) { exitCode = RX_EXIT_DEVICE_CHANGED; pipeBroken = true; break; }
                if (FAILED(hr)) { exitCode = 1; pipeBroken = true; break; }

                size_t neededFloats = static_cast<size_t>(numFrames) * static_cast<size_t>(outChannels);
                if (neededFloats > outBuf.size()) outBuf.resize(neededFloats);

                if ((flags & AUDCLNT_BUFFERFLAGS_SILENT) != 0 || !pData) {
                    std::fill_n(outBuf.data(), neededFloats, 0.0f);
                } else if (outChannels == 2) {
                    int idxL = cmap.fl >= 0 ? cmap.fl : 0;
                    int idxR = cmap.fr;
                    for (UINT32 f = 0; f < numFrames; ++f) {
                        const uint8_t* frame = pData + static_cast<size_t>(f) * blockAlign;
                        float l = read_sample(frame, idxL, isFloat, bps);
                        float r = idxR >= 0 ? read_sample(frame, idxR, isFloat, bps) : l;
                        outBuf[f * 2] = l;
                        outBuf[f * 2 + 1] = r;
                    }
                } else {
                    for (UINT32 f = 0; f < numFrames; ++f) {
                        const uint8_t* frame = pData + static_cast<size_t>(f) * blockAlign;
                        float fl  = cmap.fl  >= 0 ? read_sample(frame, cmap.fl,  isFloat, bps) : 0.0f;
                        float fr  = cmap.fr  >= 0 ? read_sample(frame, cmap.fr,  isFloat, bps) : fl;
                        float fc  = cmap.fc  >= 0 ? read_sample(frame, cmap.fc,  isFloat, bps) : 0.0f;
                        float lfe = cmap.lfe >= 0 ? read_sample(frame, cmap.lfe, isFloat, bps) : 0.0f;
                        float bl  = cmap.bl  >= 0 ? read_sample(frame, cmap.bl,  isFloat, bps) : 0.0f;
                        float br  = cmap.br  >= 0 ? read_sample(frame, cmap.br,  isFloat, bps) : bl;
                        float bc  = cmap.bc  >= 0 ? read_sample(frame, cmap.bc,  isFloat, bps) : 0.0f;
                        float sl  = cmap.sl  >= 0 ? read_sample(frame, cmap.sl,  isFloat, bps) : 0.0f;
                        float sr  = cmap.sr  >= 0 ? read_sample(frame, cmap.sr,  isFloat, bps) : sl;

                        outBuf[f * 4 + 0] = fl + 0.707f * fc + 0.35f * lfe + 0.42f * sl;
                        outBuf[f * 4 + 1] = fr + 0.707f * fc + 0.35f * lfe + 0.42f * sr;
                        outBuf[f * 4 + 2] = bl + 0.65f * sl + 0.707f * bc + 0.25f * lfe;
                        outBuf[f * 4 + 3] = br + 0.65f * sr + 0.707f * bc + 0.25f * lfe;
                    }
                }

                DWORD outBytes = static_cast<DWORD>(neededFloats * sizeof(float));
                bool okWrite = write_all_handle(hOut, outBuf.data(), outBytes);
                captureClient->ReleaseBuffer(numFrames);

                if (!okWrite) {
                    exitCode = 0;
                    pipeBroken = true;
                    break;
                }
                QueryPerformanceCounter(&lastAudio);

                hr = captureClient->GetNextPacketSize(&packetFrames);
                if (hr == RX_AUDCLNT_E_DEVICE_INVALIDATED) { exitCode = RX_EXIT_DEVICE_CHANGED; pipeBroken = true; break; }
                if (FAILED(hr)) { exitCode = 1; pipeBroken = true; break; }
            }
            if (pipeBroken) break;
        }
    } while (false);

    if (captureClient) captureClient->Release();
    if (audioClient) {
        audioClient->Stop();
        audioClient->Release();
    }
    if (pMixFormat) CoTaskMemFree(pMixFormat);
    if (device) device->Release();
    if (enumerator) enumerator->Release();
    if (timerSet) timeEndPeriod(1);
    if (hMmcss) AvRevertMmThreadCharacteristics(hMmcss);
    CoUninitialize();
    return exitCode;
}
