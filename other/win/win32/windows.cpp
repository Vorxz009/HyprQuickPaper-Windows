#include "windows.hpp"

#include <tlhelp32.h>

#include <algorithm>
#include <cstddef>
#include <cwchar>
#include <initializer_list>
#include <iterator>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#pragma comment(lib, "user32.lib")
#pragma comment(lib, "advapi32.lib")

namespace win32_integration {
namespace {

constexpr UINT wallpaper_update_flags = SPIF_UPDATEINIFILE | SPIF_SENDCHANGE;
constexpr int wca_accent_policy = 19;
constexpr int accent_enable_acrylic_blur_behind = 4;
constexpr int accent_default_flags = 2;
constexpr DWORD engine_startup_timeout_ms = 20000;
constexpr DWORD engine_poll_interval_ms = 400;
constexpr DWORD engine_open_timeout_ms = 15000;
constexpr DWORD engine_close_timeout_ms = 5000;
constexpr DWORD process_kill_wait_ms = 1000;
constexpr DWORD event_poll_interval_ms = 25;
constexpr DWORD ipc_activation_timeout_ms = 1000;
constexpr std::size_t initial_path_capacity = 1024;
constexpr std::size_t maximum_path_capacity = 32768;
constexpr wchar_t mutex_name[] = L"Local\\HyprQuickPaperPicker";
constexpr wchar_t toggle_event_name[] = L"Local\\HyprQuickPaperPickerToggle";
constexpr wchar_t activate_event_name[] = L"Local\\HyprQuickPaperPickerActivate";
constexpr wchar_t wallpaper_engine_64[] = L"wallpaper64.exe";
constexpr wchar_t wallpaper_engine_32[] = L"wallpaper32.exe";

struct AccentPolicy {
    int state;
    int flags;
    DWORD gradient_color;
    int animation_id;
};

struct WindowCompositionAttributeData {
    int attribute;
    PVOID data;
    SIZE_T size_of_data;
};

using SetWindowCompositionAttributeFn = BOOL(WINAPI*)(HWND, WindowCompositionAttributeData*);

struct NamedKey {
    std::wstring_view name;
    UINT code;
};

constexpr NamedKey named_keys[] = {
    {L"space", VK_SPACE},   {L"tab", VK_TAB},        {L"escape", VK_ESCAPE},
    {L"esc", VK_ESCAPE},    {L"enter", VK_RETURN},   {L"return", VK_RETURN},
    {L"insert", VK_INSERT}, {L"delete", VK_DELETE},  {L"del", VK_DELETE},
    {L"supr", VK_DELETE},   {L"home", VK_HOME},      {L"end", VK_END},
    {L"pageup", VK_PRIOR},  {L"pagedown", VK_NEXT},  {L"left", VK_LEFT},
    {L"up", VK_UP},         {L"right", VK_RIGHT},    {L"down", VK_DOWN}
};

struct StyleValues {
    const wchar_t* style;
    const wchar_t* tile;
};

class UniqueHandle {
public:
    UniqueHandle() = default;
    explicit UniqueHandle(HANDLE handle) noexcept
        : handle_(handle == INVALID_HANDLE_VALUE ? nullptr : handle) {}
    ~UniqueHandle() { reset(); }
    UniqueHandle(const UniqueHandle&) = delete;
    UniqueHandle& operator=(const UniqueHandle&) = delete;

    [[nodiscard]] HANDLE get() const noexcept { return handle_; }
    [[nodiscard]] explicit operator bool() const noexcept { return handle_ != nullptr; }

    void reset() noexcept {
        if (handle_) {
            CloseHandle(handle_);
            handle_ = nullptr;
        }
    }

private:
    HANDLE handle_{nullptr};
};

struct LocalFreeDeleter {
    void operator()(wchar_t* pointer) const noexcept { LocalFree(pointer); }
};

void close_and_clear(HANDLE& handle) noexcept {
    if (handle) {
        CloseHandle(handle);
        handle = nullptr;
    }
}

wchar_t ascii_lower(wchar_t c) noexcept {
    return (c >= L'A' && c <= L'Z') ? static_cast<wchar_t>(c - L'A' + L'a') : c;
}

std::wstring lower(std::wstring value) {
    for (wchar_t& c : value) c = ascii_lower(c);
    return value;
}

bool contains_key(const std::vector<UINT>& values, UINT key) {
    return std::find(values.begin(), values.end(), key) != values.end();
}

void erase_key(std::vector<UINT>& values, UINT key) {
    values.erase(std::remove(values.begin(), values.end(), key), values.end());
}

bool any_down(const std::vector<UINT>& values, std::initializer_list<UINT> keys) {
    for (UINT key : keys) {
        if (contains_key(values, key)) return true;
    }
    return false;
}

std::string narrow(const std::wstring& value) {
    if (value.empty()) return {};
    const int size = WideCharToMultiByte(CP_UTF8, 0, value.data(),
                                         static_cast<int>(value.size()),
                                         nullptr, 0, nullptr, nullptr);
    if (size <= 0) return {};
    std::string result(static_cast<std::size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(), static_cast<int>(value.size()),
                        result.data(), size, nullptr, nullptr);
    return result;
}

std::wstring win_error(DWORD code) {
    wchar_t* raw = nullptr;
    const DWORD size = FormatMessageW(FORMAT_MESSAGE_ALLOCATE_BUFFER |
                                      FORMAT_MESSAGE_FROM_SYSTEM |
                                      FORMAT_MESSAGE_IGNORE_INSERTS,
                                      nullptr, code, 0,
                                      reinterpret_cast<wchar_t*>(&raw), 0, nullptr);
    std::unique_ptr<wchar_t, LocalFreeDeleter> buffer(raw);
    std::wstring message = (size != 0 && raw != nullptr)
                               ? std::wstring(raw, size)
                               : std::wstring(L"Unknown Windows error");
    while (!message.empty() && (message.back() == L'\r' || message.back() == L'\n' ||
                                message.back() == L' '))
        message.pop_back();
    return message;
}

[[noreturn]] void throw_win32(const char* what, DWORD code) {
    throw std::runtime_error(std::string(what) + ": " + narrow(win_error(code)));
}

std::filesystem::path absolute_path(const std::filesystem::path& path) {
    std::error_code error;
    auto result = std::filesystem::absolute(path, error);
    return error ? path : result;
}

bool is_regular_file_safe(const std::filesystem::path& path) {
    std::error_code error;
    const bool result = std::filesystem::is_regular_file(path, error);
    return result && !error;
}

bool exists_safe(const std::filesystem::path& path) {
    std::error_code error;
    const bool result = std::filesystem::exists(path, error);
    return result && !error;
}

std::wstring quote_arg(const std::filesystem::path& path) {
    const std::wstring value = path.wstring();
    std::wstring result;
    result.reserve(value.size() + 2);
    result.push_back(L'"');
    std::size_t backslashes = 0;
    for (const wchar_t c : value) {
        if (c == L'\\') {
            ++backslashes;
            continue;
        }
        if (c == L'"') {
            result.append(backslashes * 2 + 1, L'\\');
            result.push_back(L'"');
        } else {
            result.append(backslashes, L'\\');
            result.push_back(c);
        }
        backslashes = 0;
    }
    result.append(backslashes * 2, L'\\');
    result.push_back(L'"');
    return result;
}

std::vector<wchar_t> command_buffer(const std::wstring& command) {
    std::vector<wchar_t> buffer(command.begin(), command.end());
    buffer.push_back(L'\0');
    return buffer;
}

bool run_process(const std::wstring& command, const std::filesystem::path& cwd,
                 DWORD timeout_ms, DWORD creation_flags, DWORD* exit_code = nullptr) {
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION info{};
    auto buffer = command_buffer(command);

    if (!CreateProcessW(nullptr, buffer.data(), nullptr, nullptr, FALSE, creation_flags,
                        nullptr, cwd.empty() ? nullptr : cwd.c_str(), &startup, &info)) {
        return false;
    }

    UniqueHandle thread(info.hThread);
    UniqueHandle process(info.hProcess);

    const bool finished = WaitForSingleObject(process.get(), timeout_ms) == WAIT_OBJECT_0;
    if (finished) {
        if (exit_code) GetExitCodeProcess(process.get(), exit_code);
    } else {
        TerminateProcess(process.get(), ERROR_TIMEOUT);
        WaitForSingleObject(process.get(), process_kill_wait_ms);
    }
    return finished;
}

bool launch_detached(const std::filesystem::path& executable) {
    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION info{};
    auto buffer = command_buffer(quote_arg(executable));
    const std::filesystem::path directory = executable.parent_path();

    if (!CreateProcessW(executable.c_str(), buffer.data(), nullptr, nullptr, FALSE,
                        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP, nullptr,
                        directory.c_str(), &startup, &info)) {
        return false;
    }
    UniqueHandle thread(info.hThread);
    UniqueHandle process(info.hProcess);
    return true;
}

bool any_process_running(std::initializer_list<const wchar_t*> names) {
    UniqueHandle snapshot(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0));
    if (!snapshot) return false;

    PROCESSENTRY32W entry{};
    entry.dwSize = sizeof(entry);
    if (!Process32FirstW(snapshot.get(), &entry)) return false;
    do {
        for (const wchar_t* name : names) {
            if (CompareStringOrdinal(entry.szExeFile, -1, name, -1, TRUE) == CSTR_EQUAL)
                return true;
        }
    } while (Process32NextW(snapshot.get(), &entry));
    return false;
}

UINT modifier_bit(const std::wstring& part) {
    if (part == L"ctrl" || part == L"control") return MOD_CONTROL;
    if (part == L"alt") return MOD_ALT;
    if (part == L"shift") return MOD_SHIFT;
    if (part == L"win" || part == L"super" || part == L"meta" || part == L"cmd")
        return MOD_WIN;
    return 0;
}

std::optional<UINT> parse_unsigned(std::wstring_view digits, UINT base, UINT limit) {
    if (digits.empty()) return std::nullopt;
    UINT value = 0;
    for (const wchar_t c : digits) {
        UINT digit = 0;
        if (c >= L'0' && c <= L'9') digit = static_cast<UINT>(c - L'0');
        else if (c >= L'a' && c <= L'f') digit = static_cast<UINT>(c - L'a') + 10;
        else return std::nullopt;
        if (digit >= base) return std::nullopt;
        value = value * base + digit;
        if (value > limit) return std::nullopt;
    }
    return value;
}

std::optional<UINT> parse_key(const std::wstring& part) {
    for (const auto& item : named_keys) {
        if (item.name == part) return item.code;
    }

    if (part.size() == 1) {
        const wchar_t c = part[0];
        if (c >= L'0' && c <= L'9') return static_cast<UINT>(c);
        if (c >= L'a' && c <= L'z') return static_cast<UINT>(c - L'a' + L'A');
        return std::nullopt;
    }

    if (part.front() == L'f') {
        const auto number = parse_unsigned(std::wstring_view(part).substr(1), 10, 24);
        if (number && *number >= 1) return static_cast<UINT>(VK_F1) + *number - 1;
    }

    if (part.size() > 2 && part[0] == L'0' && part[1] == L'x') {
        const auto code = parse_unsigned(std::wstring_view(part).substr(2), 16, 0xFE);
        if (code && *code > 0) return *code;
    }
    return std::nullopt;
}

StyleValues style_values(WallpaperStyle style) noexcept {
    switch (style) {
        case WallpaperStyle::Fill:    return {L"10", L"0"};
        case WallpaperStyle::Fit:     return {L"6", L"0"};
        case WallpaperStyle::Stretch: return {L"2", L"0"};
        case WallpaperStyle::Center:  return {L"0", L"0"};
        case WallpaperStyle::Tile:    return {L"0", L"1"};
        case WallpaperStyle::Span:    return {L"22", L"0"};
    }
    return {L"10", L"0"};
}

void write_registry_string(HKEY key, const wchar_t* name, const wchar_t* value) {
    const auto bytes = static_cast<DWORD>((std::wcslen(value) + 1) * sizeof(wchar_t));
    RegSetValueExW(key, name, 0, REG_SZ, reinterpret_cast<const BYTE*>(value), bytes);
}

SetWindowCompositionAttributeFn acrylic_function() noexcept {
    static const SetWindowCompositionAttributeFn function = []() noexcept {
        const HMODULE user32 = GetModuleHandleW(L"user32.dll");
        if (!user32) return static_cast<SetWindowCompositionAttributeFn>(nullptr);
        return reinterpret_cast<SetWindowCompositionAttributeFn>(
            GetProcAddress(user32, "SetWindowCompositionAttribute"));
    }();
    return function;
}

HWND foreground_root() noexcept {
    const HWND foreground = GetForegroundWindow();
    if (!foreground) return nullptr;
    const HWND root = GetAncestor(foreground, GA_ROOT);
    return root ? root : foreground;
}

}

bool set_wallpaper(const std::filesystem::path& image, WallpaperStyle style) {
    const auto path = absolute_path(image);
    if (!is_regular_file_safe(path))
        throw std::runtime_error("Wallpaper image does not exist: " + narrow(path.wstring()));

    const StyleValues values = style_values(style);

    HKEY key{};
    if (RegOpenKeyExW(HKEY_CURRENT_USER, L"Control Panel\\Desktop", 0, KEY_SET_VALUE,
                      &key) == ERROR_SUCCESS) {
        write_registry_string(key, L"WallpaperStyle", values.style);
        write_registry_string(key, L"TileWallpaper", values.tile);
        RegCloseKey(key);
    }

    std::wstring native = path.wstring();
    if (!SystemParametersInfoW(SPI_SETDESKWALLPAPER, 0, native.data(), wallpaper_update_flags))
        throw_win32("SystemParametersInfoW failed", GetLastError());
    return true;
}

bool wallpaper_engine_is_running() {
    return any_process_running({wallpaper_engine_64, wallpaper_engine_32});
}

bool set_wallpaper_engine(const std::filesystem::path& executable,
                          const std::filesystem::path& wallpaper) {
    const auto exe = absolute_path(executable);
    const auto file = absolute_path(wallpaper);
    if (!is_regular_file_safe(exe))
        throw std::runtime_error("Wallpaper Engine executable not found.");
    if (!exists_safe(file))
        throw std::runtime_error("Wallpaper Engine wallpaper/project not found.");

    if (!wallpaper_engine_is_running()) {
        if (!launch_detached(exe))
            throw std::runtime_error("Could not start Wallpaper Engine.");

        const ULONGLONG deadline = GetTickCount64() + engine_startup_timeout_ms;
        while (!wallpaper_engine_is_running()) {
            if (GetTickCount64() >= deadline)
                throw std::runtime_error("Wallpaper Engine startup timed out.");
            Sleep(engine_poll_interval_ms);
        }
    }

    const std::wstring command =
        quote_arg(exe) + L" -control openWallpaper -file " + quote_arg(file);
    DWORD exit_code = 0;
    if (!run_process(command, exe.parent_path(), engine_open_timeout_ms, CREATE_NO_WINDOW,
                     &exit_code) ||
        exit_code != 0)
        throw std::runtime_error("Wallpaper Engine rejected the wallpaper command.");
    return true;
}

bool close_wallpaper_engine_wallpapers(const std::filesystem::path& executable) {
    const auto exe = absolute_path(executable);
    if (!is_regular_file_safe(exe) || !wallpaper_engine_is_running()) return true;

    DWORD exit_code = 0;
    const std::wstring command = quote_arg(exe) + L" -control closeWallpaper";
    return run_process(command, exe.parent_path(), engine_close_timeout_ms,
                       CREATE_NO_WINDOW, &exit_code) &&
           exit_code == 0;
}

bool set_acrylic_backdrop(HWND hwnd, DWORD tint) {
    if (!IsWindow(hwnd)) return false;
    const auto function = acrylic_function();
    if (!function) return false;

    AccentPolicy policy{accent_enable_acrylic_blur_behind, accent_default_flags, tint, 0};
    WindowCompositionAttributeData data{wca_accent_policy, &policy, sizeof(policy)};
    return function(hwnd, &data) != FALSE;
}

void show_message_box(const std::wstring& message, const std::wstring& title, UINT flags) {
    MessageBoxW(nullptr, message.c_str(), title.c_str(), flags);
}

bool is_desktop_foreground() {
    const HWND root = foreground_root();
    if (!root) return false;
    wchar_t name[256]{};
    if (!GetClassNameW(root, name, static_cast<int>(std::size(name)))) return false;
    return std::wcscmp(name, L"Progman") == 0 || std::wcscmp(name, L"WorkerW") == 0;
}

bool is_window_foreground(HWND hwnd) {
    if (!hwnd) return false;
    const HWND root = foreground_root();
    if (!root) return false;
    const HWND target = GetAncestor(hwnd, GA_ROOT);
    return root == (target ? target : hwnd);
}

bool place_window_behind_apps(HWND hwnd) {
    const HWND desktop = FindWindowW(L"Progman", nullptr);
    if (!desktop || !IsWindow(hwnd)) return false;
    const HWND insert_after = GetWindow(desktop, GW_HWNDPREV);
    if (insert_after == hwnd) return true;
    return SetWindowPos(hwnd, insert_after, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER) != FALSE;
}

std::optional<Hotkey> parse_hotkey(const std::wstring& text) {
    std::wstring normalized = text;
    std::replace(normalized.begin(), normalized.end(), L'-', L'+');

    Hotkey result;
    result.source = text;

    std::size_t start = 0;
    while (start <= normalized.size()) {
        std::size_t end = normalized.find(L'+', start);
        if (end == std::wstring::npos) end = normalized.size();

        const std::wstring raw = normalized.substr(start, end - start);
        start = end + 1;

        const auto first = raw.find_first_not_of(L" \t");
        if (first == std::wstring::npos) continue;
        const auto last = raw.find_last_not_of(L" \t");
        const std::wstring part = lower(raw.substr(first, last - first + 1));

        if (const UINT bit = modifier_bit(part)) {
            result.modifiers |= bit;
            continue;
        }
        const auto key = parse_key(part);
        if (!key) return std::nullopt;
        if (!contains_key(result.keys, *key)) result.keys.push_back(*key);
    }

    if (!result.modifiers) return std::nullopt;
    return result;
}

std::optional<ProcessInfo> query_process(DWORD pid) {
    UniqueHandle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    if (!process) return std::nullopt;

    std::wstring path(initial_path_capacity, L'\0');
    for (;;) {
        DWORD size = static_cast<DWORD>(path.size());
        if (QueryFullProcessImageNameW(process.get(), 0, path.data(), &size)) {
            path.resize(size);
            return ProcessInfo{pid, std::move(path)};
        }
        if (GetLastError() != ERROR_INSUFFICIENT_BUFFER || path.size() >= maximum_path_capacity)
            return std::nullopt;
        path.resize(path.size() * 2);
    }
}

bool is_process_alive(DWORD pid) {
    const HANDLE raw = OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!raw) return GetLastError() == ERROR_ACCESS_DENIED;
    UniqueHandle process(raw);
    return WaitForSingleObject(process.get(), 0) == WAIT_TIMEOUT;
}

bool terminate_process(DWORD pid, DWORD timeout_ms) {
    UniqueHandle process(OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, FALSE, pid));
    if (!process) return false;
    const bool terminated = TerminateProcess(process.get(), 0) != FALSE;
    if (terminated) WaitForSingleObject(process.get(), timeout_ms);
    return terminated;
}

bool signal_named_event(const std::wstring& name, DWORD timeout_ms) {
    const ULONGLONG deadline = GetTickCount64() + timeout_ms;
    for (;;) {
        UniqueHandle event_handle(OpenEventW(EVENT_MODIFY_STATE, FALSE, name.c_str()));
        if (event_handle) return SetEvent(event_handle.get()) != FALSE;
        if (GetTickCount64() >= deadline) return false;
        Sleep(event_poll_interval_ms);
    }
}

bool request_picker_toggle(DWORD timeout_ms) {
    return signal_named_event(toggle_event_name, timeout_ms);
}

bool request_picker_activation(DWORD timeout_ms) {
    return signal_named_event(activate_event_name, timeout_ms);
}

PickerIpc::~PickerIpc() {
    close_and_clear(activate_event_);
    close_and_clear(toggle_event_);
    close_and_clear(mutex_);
}

bool PickerIpc::create_or_activate_existing() {
    if (mutex_) return toggle_event_ != nullptr && activate_event_ != nullptr;

    SetLastError(ERROR_SUCCESS);
    mutex_ = CreateMutexW(nullptr, FALSE, mutex_name);
    if (!mutex_) return false;
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        close_and_clear(mutex_);
        static_cast<void>(request_picker_activation(ipc_activation_timeout_ms));
        return false;
    }

    toggle_event_ = CreateEventW(nullptr, FALSE, FALSE, toggle_event_name);
    activate_event_ = CreateEventW(nullptr, FALSE, FALSE, activate_event_name);
    if (toggle_event_ && activate_event_) return true;

    close_and_clear(activate_event_);
    close_and_clear(toggle_event_);
    close_and_clear(mutex_);
    return false;
}

bool PickerIpc::consume_toggle() const {
    return toggle_event_ && WaitForSingleObject(toggle_event_, 0) == WAIT_OBJECT_0;
}

bool PickerIpc::consume_activation() const {
    return activate_event_ && WaitForSingleObject(activate_event_, 0) == WAIT_OBJECT_0;
}

std::vector<LowLevelHotkey*> LowLevelHotkey::instances_{};
HHOOK LowLevelHotkey::shared_hook_ = nullptr;

LowLevelHotkey::LowLevelHotkey(Hotkey hotkey, std::function<void()> callback,
                               bool allow_injected)
    : hotkey_(std::move(hotkey)),
      callback_(std::move(callback)),
      allow_injected_(allow_injected) {}

LowLevelHotkey::~LowLevelHotkey() { stop(); }

bool LowLevelHotkey::start() {
    if (hook_) return true;

    const DWORD current_thread = GetCurrentThreadId();
    if (!instances_.empty() && instances_.front()->thread_id_ != current_thread) return false;

    if (!shared_hook_) {
        shared_hook_ = SetWindowsHookExW(WH_KEYBOARD_LL, hook_proc,
                                         GetModuleHandleW(nullptr), 0);
        if (!shared_hook_) return false;
    }

    thread_id_ = current_thread;
    down_.clear();
    swallow_keyups_.clear();
    combo_active_ = false;
    modifier_chord_pending_ = false;
    modifier_chord_interrupted_ = false;
    instances_.push_back(this);
    hook_ = shared_hook_;
    return true;
}

void LowLevelHotkey::stop() {
    if (!hook_) return;
    instances_.erase(std::remove(instances_.begin(), instances_.end(), this),
                     instances_.end());
    hook_ = nullptr;
    down_.clear();
    swallow_keyups_.clear();
    combo_active_ = false;
    modifier_chord_pending_ = false;
    modifier_chord_interrupted_ = false;
    if (instances_.empty() && shared_hook_) {
        UnhookWindowsHookEx(shared_hook_);
        shared_hook_ = nullptr;
    }
}

LRESULT CALLBACK LowLevelHotkey::hook_proc(int code, WPARAM message, LPARAM data) {
    bool swallowed = false;
    for (std::size_t i = 0; i < instances_.size(); ++i) {
        if (instances_[i]->handle(code, message, data) == 1) swallowed = true;
    }
    if (swallowed) return 1;
    return CallNextHookEx(shared_hook_, code, message, data);
}

bool LowLevelHotkey::is_modifier(UINT key) const {
    return key == VK_SHIFT || key == VK_LSHIFT || key == VK_RSHIFT ||
           key == VK_CONTROL || key == VK_LCONTROL || key == VK_RCONTROL ||
           key == VK_MENU || key == VK_LMENU || key == VK_RMENU ||
           key == VK_LWIN || key == VK_RWIN;
}

bool LowLevelHotkey::modifiers_match() const {
    const bool ctrl = any_down(down_, {VK_CONTROL, VK_LCONTROL, VK_RCONTROL});
    const bool shift = any_down(down_, {VK_SHIFT, VK_LSHIFT, VK_RSHIFT});
    const bool alt = any_down(down_, {VK_MENU, VK_LMENU, VK_RMENU});
    const bool win = any_down(down_, {VK_LWIN, VK_RWIN});
    return ctrl == ((hotkey_.modifiers & MOD_CONTROL) != 0) &&
           shift == ((hotkey_.modifiers & MOD_SHIFT) != 0) &&
           alt == ((hotkey_.modifiers & MOD_ALT) != 0) &&
           win == ((hotkey_.modifiers & MOD_WIN) != 0);
}

bool LowLevelHotkey::chord_match() const {
    if (!modifiers_match()) return false;
    for (UINT key : hotkey_.keys) {
        if (!contains_key(down_, key)) return false;
    }
    return true;
}

bool LowLevelHotkey::modifier_down() const {
    for (const UINT key : down_) {
        if (is_modifier(key)) return true;
    }
    return false;
}

bool LowLevelHotkey::non_modifier_down() const {
    for (const UINT key : down_) {
        if (!is_modifier(key)) return true;
    }
    return false;
}

void LowLevelHotkey::resynchronize(UINT current) {
    std::vector<UINT> stale;
    for (const UINT key : down_) {
        if (key != current && !contains_key(swallow_keyups_, key) &&
            (GetAsyncKeyState(static_cast<int>(key)) & 0x8000) == 0) {
            stale.push_back(key);
        }
    }
    for (const UINT key : stale) erase_key(down_, key);

    if (!modifier_down()) {
        modifier_chord_pending_ = false;
        modifier_chord_interrupted_ = false;
    }
    if (!chord_match()) combo_active_ = false;
}

void LowLevelHotkey::fire() {
    try {
        if (callback_) callback_();
    } catch (...) {
    }
}

LRESULT LowLevelHotkey::handle(int code, WPARAM message, LPARAM data) {
    if (code != HC_ACTION) return 0;

    const auto* info = reinterpret_cast<const KBDLLHOOKSTRUCT*>(data);
    const bool down = message == WM_KEYDOWN || message == WM_SYSKEYDOWN;
    const bool up = message == WM_KEYUP || message == WM_SYSKEYUP;
    if (!down && !up) return 0;

    const UINT key = info->vkCode;
    resynchronize(key);
    if (down && !contains_key(down_, key)) down_.push_back(key);
    if (up) {
        erase_key(down_, key);
        if (!hotkey_.keys.empty() && !chord_match()) combo_active_ = false;
    }

    if (up && contains_key(swallow_keyups_, key)) {
        erase_key(swallow_keyups_, key);
        combo_active_ = false;
        return 1;
    }

    const bool injected = (info->flags & LLKHF_INJECTED) != 0;

    if (down) {
        if (hotkey_.keys.empty() && !is_modifier(key)) {
            if (modifier_down()) modifier_chord_interrupted_ = true;
        } else if (hotkey_.keys.empty() && modifier_chord_pending_ &&
                   !modifiers_match()) {
            modifier_chord_interrupted_ = true;
        }

        if (contains_key(swallow_keyups_, key)) return 1;

        const bool trigger = hotkey_.keys.empty()
                                 ? is_modifier(key)
                                 : key == hotkey_.keys.back();
        if (trigger && (allow_injected_ || !injected) && chord_match() &&
            !combo_active_) {
            combo_active_ = true;
            if (hotkey_.keys.empty()) {
                modifier_chord_pending_ = true;
                modifier_chord_interrupted_ =
                    modifier_chord_interrupted_ || non_modifier_down();
            } else {
                fire();
                if (!contains_key(swallow_keyups_, key))
                    swallow_keyups_.push_back(key);
                return 1;
            }
        }
    } else if (hotkey_.keys.empty() && modifier_chord_pending_) {
        if (!is_modifier(key)) modifier_chord_interrupted_ = true;

        if (!modifier_down()) {
            const bool should_fire = !modifier_chord_interrupted_ &&
                                     !non_modifier_down();
            modifier_chord_pending_ = false;
            modifier_chord_interrupted_ = false;
            combo_active_ = false;
            if (should_fire) fire();
        }
    } else if (up && !chord_match()) {
        combo_active_ = false;
        if (!modifier_down()) modifier_chord_interrupted_ = false;
    }

    return 0;
}

HotkeyDaemon::HotkeyDaemon(Hotkey open_hotkey, Hotkey close_hotkey,
                           PickerCallback open_callback, CloseCallback close_callback)
    : open_hotkey_(std::move(open_hotkey)),
      close_hotkey_(std::move(close_hotkey)),
      open_callback_(std::move(open_callback)),
      close_callback_(std::move(close_callback)) {}

HotkeyDaemon::~HotkeyDaemon() { stop(); }

int HotkeyDaemon::run() {
    stopping_ = false;

    MSG message{};
    PeekMessageW(&message, nullptr, WM_USER, WM_USER, PM_NOREMOVE);
    thread_id_ = GetCurrentThreadId();

    struct Cleanup {
        HotkeyDaemon& daemon;
        ~Cleanup() {
            for (auto& hook : daemon.hooks_) hook->stop();
            daemon.hooks_.clear();
            daemon.thread_id_ = 0;
        }
    } cleanup{*this};

    hooks_.clear();
    hooks_.push_back(std::make_unique<LowLevelHotkey>(close_hotkey_, [this] {
        if (close_callback_) PostThreadMessageW(thread_id_, WM_APP_CLOSE_PICKER, 0, 0);
    }));
    hooks_.push_back(std::make_unique<LowLevelHotkey>(open_hotkey_, [this] {
        if (open_callback_) PostThreadMessageW(thread_id_, WM_APP_OPEN_PICKER, 1, 0);
    }));

    for (auto& hook : hooks_) {
        if (!hook->start()) return 1;
    }

    while (!stopping_) {
        const BOOL result = GetMessageW(&message, nullptr, 0, 0);
        if (result <= 0) break;
        if (message.message == WM_APP_OPEN_PICKER) {
            if (open_callback_) open_callback_(message.wParam != 0);
        } else if (message.message == WM_APP_CLOSE_PICKER) {
            if (close_callback_) close_callback_();
        } else {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    return 0;
}

void HotkeyDaemon::stop() {
    stopping_ = true;
    if (const DWORD id = thread_id_) PostThreadMessageW(id, WM_QUIT, 0, 0);
}

}

namespace {

thread_local std::string hqp_last_error_text;

void hqp_capture_error(const std::exception& error) noexcept {
    try {
        hqp_last_error_text = error.what();
    } catch (...) {
        hqp_last_error_text = "Unknown native Win32 error";
    }
}

void hqp_capture_unknown_error() noexcept {
    try {
        hqp_last_error_text = "Unknown native Win32 error";
    } catch (...) {
    }
}

struct HqpHotkeyHandle {
    std::unique_ptr<win32_integration::LowLevelHotkey> hotkey;
};

win32_integration::PickerIpc& hqp_picker_ipc() {
    static win32_integration::PickerIpc picker_ipc;
    return picker_ipc;
}

}

extern "C" {

__declspec(dllexport) const char* WINAPI hqp_last_error() {
    return hqp_last_error_text.c_str();
}

__declspec(dllexport) int WINAPI hqp_set_wallpaper(const wchar_t* path, int style) {
    try {
        hqp_last_error_text.clear();
        if (!path) throw std::invalid_argument("Wallpaper path is empty.");
        using win32_integration::WallpaperStyle;
        WallpaperStyle native_style = WallpaperStyle::Fill;
        switch (style) {
            case 1: native_style = WallpaperStyle::Fit; break;
            case 2: native_style = WallpaperStyle::Stretch; break;
            case 3: native_style = WallpaperStyle::Center; break;
            case 4: native_style = WallpaperStyle::Tile; break;
            case 5: native_style = WallpaperStyle::Span; break;
            default: break;
        }
        return win32_integration::set_wallpaper(path, native_style) ? 1 : 0;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_wallpaper_engine_is_running() {
    return win32_integration::wallpaper_engine_is_running() ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_set_wallpaper_engine(
    const wchar_t* executable, const wchar_t* wallpaper) {
    try {
        hqp_last_error_text.clear();
        if (!executable || !wallpaper)
            throw std::invalid_argument("Wallpaper Engine paths are empty.");
        return win32_integration::set_wallpaper_engine(executable, wallpaper) ? 1 : 0;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_close_wallpaper_engine_wallpapers(
    const wchar_t* executable) {
    try {
        hqp_last_error_text.clear();
        if (!executable) throw std::invalid_argument("Wallpaper Engine path is empty.");
        return win32_integration::close_wallpaper_engine_wallpapers(executable) ? 1 : 0;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_set_acrylic_backdrop(
    UINT_PTR hwnd, DWORD tint) {
    return win32_integration::set_acrylic_backdrop(
               reinterpret_cast<HWND>(hwnd), tint)
               ? 1
               : 0;
}

__declspec(dllexport) void WINAPI hqp_show_message_box(
    const wchar_t* message, const wchar_t* title, UINT flags) {
    win32_integration::show_message_box(
        message ? message : L"",
        title ? title : L"HyprQuickPaper",
        flags);
}

__declspec(dllexport) int WINAPI hqp_is_desktop_foreground() {
    return win32_integration::is_desktop_foreground() ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_is_window_foreground(UINT_PTR hwnd) {
    return win32_integration::is_window_foreground(reinterpret_cast<HWND>(hwnd))
               ? 1
               : 0;
}

__declspec(dllexport) int WINAPI hqp_place_window_behind_apps(UINT_PTR hwnd) {
    return win32_integration::place_window_behind_apps(reinterpret_cast<HWND>(hwnd))
               ? 1
               : 0;
}

__declspec(dllexport) int WINAPI hqp_parse_hotkey(
    const wchar_t* text, UINT* modifiers, UINT* keys, UINT capacity, UINT* key_count) {
    try {
        hqp_last_error_text.clear();
        if (!text || !modifiers || !key_count)
            throw std::invalid_argument("Invalid hotkey output buffer.");
        const auto parsed = win32_integration::parse_hotkey(text);
        if (!parsed) throw std::invalid_argument("Invalid hotkey configuration.");
        if (parsed->keys.size() > capacity || (!keys && !parsed->keys.empty()))
            throw std::invalid_argument("Hotkey contains too many keys.");
        *modifiers = parsed->modifiers;
        *key_count = static_cast<UINT>(parsed->keys.size());
        if (!parsed->keys.empty())
            std::copy(parsed->keys.begin(), parsed->keys.end(), keys);
        return 1;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_process_image(
    DWORD pid, wchar_t* buffer, UINT capacity) {
    try {
        hqp_last_error_text.clear();
        if (!buffer || capacity == 0)
            throw std::invalid_argument("Invalid process path buffer.");
        const auto process = win32_integration::query_process(pid);
        if (!process) return 0;
        if (process->image_path.size() + 1 > capacity)
            throw std::invalid_argument("Process image path buffer is too small.");
        std::copy(process->image_path.begin(), process->image_path.end(), buffer);
        buffer[process->image_path.size()] = L'\0';
        return 1;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_is_process_alive(DWORD pid) {
    return win32_integration::is_process_alive(pid) ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_terminate_process(DWORD pid, DWORD timeout_ms) {
    return win32_integration::terminate_process(pid, timeout_ms) ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_request_picker_toggle(DWORD timeout_ms) {
    return win32_integration::request_picker_toggle(timeout_ms) ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_request_picker_activation(DWORD timeout_ms) {
    return win32_integration::request_picker_activation(timeout_ms) ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_picker_ipc_start() {
    try {
        hqp_last_error_text.clear();
        return hqp_picker_ipc().create_or_activate_existing() ? 1 : 0;
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 0;
}

__declspec(dllexport) int WINAPI hqp_picker_consume_toggle() {
    return hqp_picker_ipc().consume_toggle() ? 1 : 0;
}

__declspec(dllexport) int WINAPI hqp_picker_consume_activation() {
    return hqp_picker_ipc().consume_activation() ? 1 : 0;
}

__declspec(dllexport) void* WINAPI hqp_hotkey_create(
    UINT modifiers, const UINT* keys, UINT key_count,
    HqpHotkeyCallback callback, void* context, int allow_injected) {
    try {
        hqp_last_error_text.clear();
        if (!callback || (key_count != 0 && !keys))
            throw std::invalid_argument("Invalid native hotkey callback or keys.");
        win32_integration::Hotkey hotkey;
        hotkey.modifiers = modifiers;
        hotkey.source = L"HyprQuickPaper";
        if (key_count != 0) hotkey.keys.assign(keys, keys + key_count);

        auto handle = std::make_unique<HqpHotkeyHandle>();
        handle->hotkey = std::make_unique<win32_integration::LowLevelHotkey>(
            std::move(hotkey),
            [callback, context] { callback(context); },
            allow_injected != 0);
        return handle.release();
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return nullptr;
}

__declspec(dllexport) int WINAPI hqp_hotkey_start(void* opaque) {
    if (!opaque) return 0;
    auto* handle = static_cast<HqpHotkeyHandle*>(opaque);
    return handle->hotkey && handle->hotkey->start() ? 1 : 0;
}

__declspec(dllexport) void WINAPI hqp_hotkey_stop(void* opaque) {
    if (!opaque) return;
    auto* handle = static_cast<HqpHotkeyHandle*>(opaque);
    if (handle->hotkey) handle->hotkey->stop();
}

__declspec(dllexport) void WINAPI hqp_hotkey_destroy(void* opaque) {
    if (!opaque) return;
    auto* handle = static_cast<HqpHotkeyHandle*>(opaque);
    if (handle->hotkey) handle->hotkey->stop();
    delete handle;
}

__declspec(dllexport) int WINAPI hqp_hotkey_daemon_run(
    const wchar_t* open_hotkey, const wchar_t* close_hotkey,
    HqpOpenCallback open_callback, HqpCloseCallback close_callback,
    void* context) {
    try {
        hqp_last_error_text.clear();
        if (!open_hotkey || !close_hotkey || !open_callback || !close_callback)
            throw std::invalid_argument("Invalid native hotkey daemon arguments.");
        const auto open = win32_integration::parse_hotkey(open_hotkey);
        const auto close = win32_integration::parse_hotkey(close_hotkey);
        if (!open || !close)
            throw std::invalid_argument("Invalid native hotkey configuration.");

        win32_integration::HotkeyDaemon daemon(
            *open,
            *close,
            [open_callback, context](bool focus_on_open) {
                open_callback(context, focus_on_open ? 1 : 0);
            },
            [close_callback, context] { close_callback(context); });
        return daemon.run();
    } catch (const std::exception& error) {
        hqp_capture_error(error);
    } catch (...) {
        hqp_capture_unknown_error();
    }
    return 1;
}

}
