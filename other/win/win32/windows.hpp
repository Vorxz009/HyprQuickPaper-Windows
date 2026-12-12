#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <atomic>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <vector>

namespace win32_integration {

enum class WallpaperStyle : std::uint8_t { Fill, Fit, Stretch, Center, Tile, Span };

struct Hotkey {
    UINT modifiers{};
    std::vector<UINT> keys;
    std::wstring source;
};

struct ProcessInfo {
    DWORD pid{};
    std::wstring image_path;
};

inline constexpr UINT WM_APP_OPEN_PICKER = WM_APP + 1;
inline constexpr UINT WM_APP_CLOSE_PICKER = WM_APP + 2;
inline constexpr DWORD default_acrylic_tint = 0xB63D3125;
inline constexpr DWORD default_terminate_timeout_ms = 3000;

[[nodiscard]] bool set_wallpaper(const std::filesystem::path& image,
                                 WallpaperStyle style = WallpaperStyle::Fill);
[[nodiscard]] bool wallpaper_engine_is_running();
[[nodiscard]] bool set_wallpaper_engine(const std::filesystem::path& executable,
                                        const std::filesystem::path& wallpaper);
[[nodiscard]] bool close_wallpaper_engine_wallpapers(const std::filesystem::path& executable);

[[nodiscard]] bool set_acrylic_backdrop(HWND hwnd, DWORD tint = default_acrylic_tint);
[[nodiscard]] bool is_desktop_foreground();
[[nodiscard]] bool is_window_foreground(HWND hwnd);
[[nodiscard]] bool place_window_behind_apps(HWND hwnd);
void show_message_box(const std::wstring& message,
                      const std::wstring& title = L"HyprQuickPaper",
                      UINT flags = MB_ICONERROR);

[[nodiscard]] std::optional<Hotkey> parse_hotkey(const std::wstring& text);
[[nodiscard]] std::optional<ProcessInfo> query_process(DWORD pid);
[[nodiscard]] bool is_process_alive(DWORD pid);
[[nodiscard]] bool terminate_process(DWORD pid,
                                     DWORD timeout_ms = default_terminate_timeout_ms);

[[nodiscard]] bool signal_named_event(const std::wstring& name, DWORD timeout_ms = 0);
[[nodiscard]] bool request_picker_toggle(DWORD timeout_ms = 0);
[[nodiscard]] bool request_picker_activation(DWORD timeout_ms = 0);

class PickerIpc {
public:
    PickerIpc() = default;
    ~PickerIpc();
    PickerIpc(const PickerIpc&) = delete;
    PickerIpc& operator=(const PickerIpc&) = delete;
    PickerIpc(PickerIpc&&) = delete;
    PickerIpc& operator=(PickerIpc&&) = delete;

    [[nodiscard]] bool create_or_activate_existing();
    [[nodiscard]] bool consume_toggle() const;
    [[nodiscard]] bool consume_activation() const;

private:
    HANDLE mutex_{nullptr};
    HANDLE toggle_event_{nullptr};
    HANDLE activate_event_{nullptr};
};

class LowLevelHotkey {
public:
    LowLevelHotkey(Hotkey hotkey, std::function<void()> callback,
                   bool allow_injected = false);
    ~LowLevelHotkey();
    LowLevelHotkey(const LowLevelHotkey&) = delete;
    LowLevelHotkey& operator=(const LowLevelHotkey&) = delete;
    LowLevelHotkey(LowLevelHotkey&&) = delete;
    LowLevelHotkey& operator=(LowLevelHotkey&&) = delete;

    [[nodiscard]] bool start();
    void stop();

private:
    static LRESULT CALLBACK hook_proc(int code, WPARAM message, LPARAM data);
    LRESULT handle(int code, WPARAM message, LPARAM data);
    [[nodiscard]] bool modifiers_match() const;
    [[nodiscard]] bool chord_match() const;
    [[nodiscard]] bool is_modifier(UINT key) const;
    [[nodiscard]] bool modifier_down() const;
    [[nodiscard]] bool non_modifier_down() const;
    void resynchronize(UINT current);
    void fire();

    Hotkey hotkey_;
    std::function<void()> callback_;
    bool allow_injected_{false};
    HHOOK hook_{nullptr};
    std::vector<UINT> down_;
    std::vector<UINT> swallow_keyups_;
    bool combo_active_{false};
    bool modifier_chord_pending_{false};
    bool modifier_chord_interrupted_{false};
    DWORD thread_id_{0};
    static std::vector<LowLevelHotkey*> instances_;
    static HHOOK shared_hook_;
};

class HotkeyDaemon {
public:
    using PickerCallback = std::function<void(bool focus_on_open)>;
    using CloseCallback = std::function<void()>;

    HotkeyDaemon(Hotkey open_hotkey, Hotkey close_hotkey,
                 PickerCallback open_callback, CloseCallback close_callback);
    ~HotkeyDaemon();
    HotkeyDaemon(const HotkeyDaemon&) = delete;
    HotkeyDaemon& operator=(const HotkeyDaemon&) = delete;
    HotkeyDaemon(HotkeyDaemon&&) = delete;
    HotkeyDaemon& operator=(HotkeyDaemon&&) = delete;

    int run();
    void stop();

private:
    Hotkey open_hotkey_;
    Hotkey close_hotkey_;
    PickerCallback open_callback_;
    CloseCallback close_callback_;
    std::atomic<DWORD> thread_id_{0};
    std::vector<std::unique_ptr<LowLevelHotkey>> hooks_;
    std::atomic_bool stopping_{false};
};

}

using HqpHotkeyCallback = void(CALLBACK*)(void*);
using HqpOpenCallback = void(CALLBACK*)(void*, int);
using HqpCloseCallback = void(CALLBACK*)(void*);

extern "C" {
__declspec(dllexport) const char* WINAPI hqp_last_error();
__declspec(dllexport) int WINAPI hqp_set_wallpaper(const wchar_t* path, int style);
__declspec(dllexport) int WINAPI hqp_wallpaper_engine_is_running();
__declspec(dllexport) int WINAPI hqp_set_wallpaper_engine(
    const wchar_t* executable, const wchar_t* wallpaper);
__declspec(dllexport) int WINAPI hqp_close_wallpaper_engine_wallpapers(
    const wchar_t* executable);
__declspec(dllexport) int WINAPI hqp_set_acrylic_backdrop(UINT_PTR hwnd, DWORD tint);
__declspec(dllexport) void WINAPI hqp_show_message_box(
    const wchar_t* message, const wchar_t* title, UINT flags);
__declspec(dllexport) int WINAPI hqp_is_desktop_foreground();
__declspec(dllexport) int WINAPI hqp_is_window_foreground(UINT_PTR hwnd);
__declspec(dllexport) int WINAPI hqp_place_window_behind_apps(UINT_PTR hwnd);
__declspec(dllexport) int WINAPI hqp_parse_hotkey(
    const wchar_t* text, UINT* modifiers, UINT* keys, UINT capacity,
    UINT* key_count);
__declspec(dllexport) int WINAPI hqp_process_image(
    DWORD pid, wchar_t* buffer, UINT capacity);
__declspec(dllexport) int WINAPI hqp_is_process_alive(DWORD pid);
__declspec(dllexport) int WINAPI hqp_terminate_process(DWORD pid, DWORD timeout_ms);
__declspec(dllexport) int WINAPI hqp_request_picker_toggle(DWORD timeout_ms);
__declspec(dllexport) int WINAPI hqp_request_picker_activation(DWORD timeout_ms);
__declspec(dllexport) int WINAPI hqp_picker_ipc_start();
__declspec(dllexport) int WINAPI hqp_picker_consume_toggle();
__declspec(dllexport) int WINAPI hqp_picker_consume_activation();
__declspec(dllexport) void* WINAPI hqp_hotkey_create(
    UINT modifiers, const UINT* keys, UINT key_count,
    HqpHotkeyCallback callback, void* context, int allow_injected);
__declspec(dllexport) int WINAPI hqp_hotkey_start(void* opaque);
__declspec(dllexport) void WINAPI hqp_hotkey_stop(void* opaque);
__declspec(dllexport) void WINAPI hqp_hotkey_destroy(void* opaque);
__declspec(dllexport) int WINAPI hqp_hotkey_daemon_run(
    const wchar_t* open_hotkey, const wchar_t* close_hotkey,
    HqpOpenCallback open_callback, HqpCloseCallback close_callback,
    void* context);
}
