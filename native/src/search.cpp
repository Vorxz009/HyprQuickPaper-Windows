#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <windowsx.h>
#include <commctrl.h>
#include <d2d1.h>
#include <d2d1helper.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <dcomp.h>
#include <dwrite.h>
#include <dxgi1_3.h>
#include <wrl/client.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <filesystem>
#include <iterator>
#include <memory>
#include <string>

using Microsoft::WRL::ComPtr;

namespace {

constexpr wchar_t kWindowClass[] = L"HyprQuickPaperNativeSearchBar";
constexpr UINT_PTR kAnimationTimer = 1;
constexpr UINT kChangedEvent = 1;
constexpr UINT kSubmitEvent = 2;
constexpr UINT kCloseEvent = 3;
constexpr UINT kClearEvent = 4;

using SearchBarCallback = void(__cdecl*)(int, const wchar_t*);

struct Constants {
    float width;
    float height;
    float hover;
    float focus;
    float press;
    float clear;
    float time;
    float padding;
};

struct Surface {
    ComPtr<ID3D11Texture2D> texture;
    ComPtr<ID3D11RenderTargetView> renderTarget;
    ComPtr<ID2D1RenderTarget> d2dTarget;
    ComPtr<ID2D1SolidColorBrush> textBrush;
    ComPtr<ID2D1SolidColorBrush> inputBrush;
    ComPtr<ID2D1SolidColorBrush> inputOutlineBrush;
    ComPtr<ID2D1SolidColorBrush> iconBrush;
    ComPtr<ID2D1SolidColorBrush> buttonBrush;
    ComPtr<ID2D1SolidColorBrush> buttonOutlineBrush;
};

struct SearchBar {
    HWND window = nullptr;
    HWND edit = nullptr;
    HFONT font = nullptr;
    int width = 1;
    int height = 1;
    bool ready = false;
    bool trackingMouse = false;
    bool trackingEditMouse = false;
    bool hasText = false;
    bool clearTarget = false;
    bool pressTarget = false;
    float hover = 0.0f;
    float hoverTarget = 0.0f;
    float focus = 0.0f;
    float focusTarget = 0.0f;
    float press = 0.0f;
    float clear = 0.0f;
    float time = 0.0f;
    SearchBarCallback callback = nullptr;

    ComPtr<ID3D11Device> d3dDevice;
    ComPtr<ID3D11DeviceContext> d3dContext;
    ComPtr<IDXGISwapChain1> swapChain;
    ComPtr<IDXGISwapChain3> swapChain3;
    ComPtr<ID3D11VertexShader> vertexShader;
    ComPtr<ID3D11PixelShader> pixelShader;
    ComPtr<ID3D11Buffer> constants;
    ComPtr<IDCompositionDevice> compositionDevice;
    ComPtr<IDCompositionTarget> compositionTarget;
    ComPtr<IDCompositionVisual> compositionVisual;
    ComPtr<ID2D1Factory> d2dFactory;
    ComPtr<IDWriteFactory> writeFactory;
    ComPtr<IDWriteTextFormat> textFormat;
    Surface surface;
};

SearchBar* g_searchBar = nullptr;
std::wstring g_lastError;

void SetError(const wchar_t* operation, HRESULT result) {
    wchar_t buffer[256]{};
    swprintf_s(
        buffer,
        L"%s failed (HRESULT 0x%08X).",
        operation,
        static_cast<unsigned int>(result)
    );
    g_lastError = buffer;
}

HRESULT ReportFailure(const wchar_t* operation, HRESULT result) {
    SetError(operation, result);
    return result;
}

std::filesystem::path GetShaderPath() {
    HMODULE module = nullptr;
    GetModuleHandleExW(
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
            GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
        reinterpret_cast<LPCWSTR>(&GetShaderPath),
        &module
    );
    wchar_t modulePath[MAX_PATH]{};
    const DWORD length = GetModuleFileNameW(module, modulePath, MAX_PATH);
    if (length == 0 || length == MAX_PATH) {
        return {};
    }
    return std::filesystem::path(modulePath).parent_path() /
           L"shaders" / L"surface.hlsl";
}

HRESULT CreateSurfaceTargets(SearchBar& bar) {
    auto& surface = bar.surface;
    surface = {};

    D3D11_TEXTURE2D_DESC textureDescription{};
    textureDescription.Width = static_cast<UINT>(bar.width);
    textureDescription.Height = static_cast<UINT>(bar.height);
    textureDescription.MipLevels = 1;
    textureDescription.ArraySize = 1;
    textureDescription.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    textureDescription.SampleDesc.Count = 1;
    textureDescription.Usage = D3D11_USAGE_DEFAULT;
    textureDescription.BindFlags = D3D11_BIND_RENDER_TARGET;
    HRESULT result = bar.d3dDevice->CreateTexture2D(
        &textureDescription,
        nullptr,
        surface.texture.GetAddressOf()
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating the offscreen surface texture", result);
    }

    D3D11_RENDER_TARGET_VIEW_DESC renderTargetDescription{};
    renderTargetDescription.Format = textureDescription.Format;
    renderTargetDescription.ViewDimension = D3D11_RTV_DIMENSION_TEXTURE2D;
    result = bar.d3dDevice->CreateRenderTargetView(
        surface.texture.Get(),
        &renderTargetDescription,
        surface.renderTarget.GetAddressOf()
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating the surface render target", result);
    }

    ComPtr<IDXGISurface> dxgiSurface;
    result = surface.texture.As(&dxgiSurface);
    if (FAILED(result)) {
        return ReportFailure(L"Querying the offscreen surface", result);
    }

    const D2D1_RENDER_TARGET_PROPERTIES properties =
        D2D1::RenderTargetProperties(
            D2D1_RENDER_TARGET_TYPE_DEFAULT,
            D2D1::PixelFormat(
                DXGI_FORMAT_B8G8R8A8_UNORM,
                D2D1_ALPHA_MODE_PREMULTIPLIED
            )
        );
    result = bar.d2dFactory->CreateDxgiSurfaceRenderTarget(
        dxgiSurface.Get(),
        &properties,
        &surface.d2dTarget
    );
    if (FAILED(result)) {
        return ReportFailure(
            L"ID2D1Factory::CreateDxgiSurfaceRenderTarget",
            result
        );
    }

    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.56f),
        &surface.textBrush
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating Direct2D text brush", result);
    }
    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(0.96f, 0.98f, 1.0f, 0.96f),
        &surface.inputBrush
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating Direct2D input brush", result);
    }
    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(0.82f, 0.93f, 1.0f, 0.82f),
        &surface.inputOutlineBrush
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating Direct2D input outline brush", result);
    }
    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.76f),
        &surface.iconBrush
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating Direct2D icon brush", result);
    }
    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.14f),
        &surface.buttonBrush
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating Direct2D button brush", result);
    }
    result = surface.d2dTarget->CreateSolidColorBrush(
        D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.34f),
        &surface.buttonOutlineBrush
    );
    if (FAILED(result)) {
        return ReportFailure(
            L"Creating Direct2D button outline brush",
            result
        );
    }
    return S_OK;
}

HRESULT InitializeRenderer(SearchBar& bar) {
    D3D_FEATURE_LEVEL featureLevel{};
    HRESULT result = S_OK;
    constexpr std::array featureLevels{
        D3D_FEATURE_LEVEL_11_1,
        D3D_FEATURE_LEVEL_11_0,
        D3D_FEATURE_LEVEL_10_1,
        D3D_FEATURE_LEVEL_10_0,
    };
    UINT flags = D3D11_CREATE_DEVICE_BGRA_SUPPORT;
#if defined(_DEBUG)
    flags |= D3D11_CREATE_DEVICE_DEBUG;
#endif

    result = D3D11CreateDevice(
        nullptr,
        D3D_DRIVER_TYPE_HARDWARE,
        nullptr,
        flags,
        featureLevels.data(),
        static_cast<UINT>(featureLevels.size()),
        D3D11_SDK_VERSION,
        &bar.d3dDevice,
        &featureLevel,
        &bar.d3dContext
    );
    if (FAILED(result)) {
        result = D3D11CreateDevice(
            nullptr,
            D3D_DRIVER_TYPE_WARP,
            nullptr,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            featureLevels.data(),
            static_cast<UINT>(featureLevels.size()),
            D3D11_SDK_VERSION,
            &bar.d3dDevice,
            &featureLevel,
            &bar.d3dContext
        );
    }
    if (FAILED(result)) {
        return ReportFailure(L"D3D11CreateDevice", result);
    }

    ComPtr<IDXGIDevice> dxgiDevice;
    result = bar.d3dDevice.As(&dxgiDevice);
    if (FAILED(result)) {
        return ReportFailure(L"Querying IDXGIDevice", result);
    }
    ComPtr<IDXGIAdapter> adapter;
    result = dxgiDevice->GetAdapter(&adapter);
    if (FAILED(result)) {
        return ReportFailure(L"IDXGIDevice::GetAdapter", result);
    }
    ComPtr<IDXGIFactory2> factory;
    result = adapter->GetParent(IID_PPV_ARGS(&factory));
    if (FAILED(result)) {
        return ReportFailure(L"IDXGIAdapter::GetParent", result);
    }

    DXGI_SWAP_CHAIN_DESC1 swapChainDescription{};
    swapChainDescription.Width = static_cast<UINT>(bar.width);
    swapChainDescription.Height = static_cast<UINT>(bar.height);
    swapChainDescription.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    swapChainDescription.SampleDesc.Count = 1;
    swapChainDescription.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    swapChainDescription.BufferCount = 2;
    swapChainDescription.Scaling = DXGI_SCALING_STRETCH;
    swapChainDescription.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
    swapChainDescription.AlphaMode = DXGI_ALPHA_MODE_PREMULTIPLIED;
    result = factory->CreateSwapChainForComposition(
        bar.d3dDevice.Get(),
        &swapChainDescription,
        nullptr,
        &bar.swapChain
    );
    if (FAILED(result)) {
        return ReportFailure(L"CreateSwapChainForComposition", result);
    }
    result = bar.swapChain.As(&bar.swapChain3);
    if (FAILED(result)) {
        return ReportFailure(L"Querying IDXGISwapChain3", result);
    }

    result = DCompositionCreateDevice(
        dxgiDevice.Get(),
        IID_PPV_ARGS(&bar.compositionDevice)
    );
    if (FAILED(result)) {
        return ReportFailure(L"DCompositionCreateDevice", result);
    }
    result = bar.compositionDevice->CreateTargetForHwnd(
        bar.window,
        TRUE,
        &bar.compositionTarget
    );
    if (FAILED(result)) {
        return ReportFailure(L"CreateTargetForHwnd", result);
    }
    result = bar.compositionDevice->CreateVisual(&bar.compositionVisual);
    if (FAILED(result)) {
        return ReportFailure(L"IDCompositionDevice::CreateVisual", result);
    }
    result = bar.compositionVisual->SetContent(bar.swapChain.Get());
    if (FAILED(result)) {
        return ReportFailure(L"IDCompositionVisual::SetContent", result);
    }
    result = bar.compositionTarget->SetRoot(bar.compositionVisual.Get());
    if (FAILED(result)) {
        return ReportFailure(L"IDCompositionTarget::SetRoot", result);
    }

    const auto shaderPath = GetShaderPath();
    ComPtr<ID3DBlob> vertexCode;
    ComPtr<ID3DBlob> pixelCode;
    ComPtr<ID3DBlob> errors;
    result = D3DCompileFromFile(
        shaderPath.c_str(),
        nullptr,
        D3D_COMPILE_STANDARD_FILE_INCLUDE,
        "VSMain",
        "vs_5_0",
        D3DCOMPILE_ENABLE_STRICTNESS,
        0,
        &vertexCode,
        &errors
    );
    if (FAILED(result)) {
        return ReportFailure(L"Compiling the surface vertex shader", result);
    }
    result = D3DCompileFromFile(
        shaderPath.c_str(),
        nullptr,
        D3D_COMPILE_STANDARD_FILE_INCLUDE,
        "PSMain",
        "ps_5_0",
        D3DCOMPILE_ENABLE_STRICTNESS,
        0,
        &pixelCode,
        &errors
    );
    if (FAILED(result)) {
        return ReportFailure(L"Compiling the surface pixel shader", result);
    }

    result = bar.d3dDevice->CreateVertexShader(
        vertexCode->GetBufferPointer(),
        vertexCode->GetBufferSize(),
        nullptr,
        &bar.vertexShader
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating the surface vertex shader", result);
    }
    result = bar.d3dDevice->CreatePixelShader(
        pixelCode->GetBufferPointer(),
        pixelCode->GetBufferSize(),
        nullptr,
        &bar.pixelShader
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating the surface pixel shader", result);
    }

    D3D11_BUFFER_DESC bufferDescription{};
    bufferDescription.ByteWidth = sizeof(Constants);
    bufferDescription.Usage = D3D11_USAGE_DYNAMIC;
    bufferDescription.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    bufferDescription.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    result = bar.d3dDevice->CreateBuffer(
        &bufferDescription,
        nullptr,
        &bar.constants
    );
    if (FAILED(result)) {
        return ReportFailure(L"Creating the shader constant buffer", result);
    }

    result = D2D1CreateFactory(
        D2D1_FACTORY_TYPE_SINGLE_THREADED,
        bar.d2dFactory.GetAddressOf()
    );
    if (FAILED(result)) {
        return ReportFailure(L"D2D1CreateFactory", result);
    }
    result = DWriteCreateFactory(
        DWRITE_FACTORY_TYPE_SHARED,
        __uuidof(IDWriteFactory),
        reinterpret_cast<IUnknown**>(bar.writeFactory.GetAddressOf())
    );
    if (FAILED(result)) {
        return ReportFailure(L"DWriteCreateFactory", result);
    }
    result = bar.writeFactory->CreateTextFormat(
        L"Segoe UI",
        nullptr,
        DWRITE_FONT_WEIGHT_NORMAL,
        DWRITE_FONT_STYLE_NORMAL,
        DWRITE_FONT_STRETCH_NORMAL,
        15.0f,
        L"es-MX",
        &bar.textFormat
    );
    if (FAILED(result)) {
        return ReportFailure(L"IDWriteFactory::CreateTextFormat", result);
    }
    bar.textFormat->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);

    result = CreateSurfaceTargets(bar);
    if (FAILED(result)) {
        if (g_lastError.empty()) {
            return ReportFailure(
                L"Creating Direct2D swap-chain targets",
                result
            );
        }
        return result;
    }
    result = bar.compositionDevice->Commit();
    if (FAILED(result)) {
        return ReportFailure(L"IDCompositionDevice::Commit", result);
    }
    return S_OK;
}

void DrawDirectWriteOverlay(SearchBar& bar, Surface& surface) {
    auto* target = surface.d2dTarget.Get();
    target->BeginDraw();

    RECT editRect{};
    if (bar.edit != nullptr && GetClientRect(bar.edit, &editRect)) {
        MapWindowPoints(
            bar.edit,
            bar.window,
            reinterpret_cast<POINT*>(&editRect),
            2
        );
        const D2D1_ROUNDED_RECT inputBackground{
            D2D1::RectF(
                static_cast<float>(editRect.left),
                static_cast<float>(editRect.top),
                static_cast<float>(editRect.right),
                static_cast<float>(editRect.bottom)
            ),
            14.0f,
            14.0f,
        };
        target->DrawRoundedRectangle(
            inputBackground,
            surface.inputOutlineBrush.Get(),
            1.25f
        );
    }

    if (!bar.hasText) {
        const D2D1_RECT_F placeholder{
            65.0f,
            0.0f,
            static_cast<float>(bar.width - 92),
            static_cast<float>(bar.height),
        };
        constexpr wchar_t text[] = L"Search Wallpapers";
        target->DrawText(
            text,
            static_cast<UINT32>(std::size(text) - 1),
            bar.textFormat.Get(),
            placeholder,
            surface.textBrush.Get(),
            D2D1_DRAW_TEXT_OPTIONS_CLIP,
            DWRITE_MEASURING_MODE_NATURAL
        );
    } else if (bar.edit != nullptr) {
        const int length = GetWindowTextLengthW(bar.edit);
        if (length > 0) {
            std::wstring text(static_cast<size_t>(length) + 1, L'\0');
            const int copied = GetWindowTextW(
                bar.edit,
                text.data(),
                length + 1
            );
            text.resize(static_cast<size_t>(std::max(copied, 0)));

            RECT textEditRect{};
            if (GetClientRect(bar.edit, &textEditRect)) {
                MapWindowPoints(
                    bar.edit,
                    bar.window,
                    reinterpret_cast<POINT*>(&textEditRect),
                    2
                );
                const D2D1_RECT_F inputBounds{
                    static_cast<float>(textEditRect.left + 2),
                    static_cast<float>(textEditRect.top),
                    static_cast<float>(textEditRect.right - 2),
                    static_cast<float>(textEditRect.bottom),
                };
                target->DrawText(
                    text.data(),
                    static_cast<UINT32>(text.size()),
                    bar.textFormat.Get(),
                    inputBounds,
                    surface.inputBrush.Get(),
                    D2D1_DRAW_TEXT_OPTIONS_CLIP,
                    DWRITE_MEASURING_MODE_NATURAL
                );
            }
        }
    }

    if (bar.edit != nullptr && GetFocus() == bar.edit) {
        POINT caret{};
        if (GetCaretPos(&caret)) {
            MapWindowPoints(bar.edit, bar.window, &caret, 1);
            target->DrawLine(
                D2D1::Point2F(
                    static_cast<float>(caret.x),
                    static_cast<float>(caret.y - 8)
                ),
                D2D1::Point2F(
                    static_cast<float>(caret.x),
                    static_cast<float>(caret.y + 8)
                ),
                surface.inputBrush.Get(),
                1.4f
            );
        }
    }

    const float centerY = static_cast<float>(bar.height) * 0.5f;
    target->DrawEllipse(
        D2D1::Ellipse(D2D1::Point2F(29.0f, centerY - 2.0f), 6.0f, 6.0f),
        surface.iconBrush.Get(),
        1.8f
    );
    target->DrawLine(
        D2D1::Point2F(33.5f, centerY + 2.5f),
        D2D1::Point2F(39.0f, centerY + 8.0f),
        surface.iconBrush.Get(),
        1.8f
    );

    if (bar.clear > 0.01f) {
        surface.buttonBrush->SetOpacity(0.18f * bar.clear);
        surface.buttonOutlineBrush->SetOpacity(0.34f * bar.clear);
        const float left = static_cast<float>(bar.width - 55);
        const float top = centerY - 18.0f;
        const D2D1_ROUNDED_RECT button{
            D2D1::RectF(left, top, left + 36.0f, top + 36.0f),
            11.0f,
            11.0f,
        };
        target->FillRoundedRectangle(button, surface.buttonBrush.Get());
        target->DrawRoundedRectangle(
            button,
            surface.buttonOutlineBrush.Get(),
            1.0f
        );
        surface.iconBrush->SetOpacity(bar.clear);
        target->DrawLine(
            D2D1::Point2F(left + 11.0f, top + 11.0f),
            D2D1::Point2F(left + 25.0f, top + 25.0f),
            surface.iconBrush.Get(),
            1.8f
        );
        target->DrawLine(
            D2D1::Point2F(left + 25.0f, top + 11.0f),
            D2D1::Point2F(left + 11.0f, top + 25.0f),
            surface.iconBrush.Get(),
            1.8f
        );
        surface.iconBrush->SetOpacity(1.0f);
    }

    const HRESULT result = target->EndDraw();
    if (FAILED(result)) {
        SetError(L"Direct2D overlay rendering", result);
    }
}

void Render(SearchBar& bar) {
    if (!bar.ready || !bar.swapChain3) {
        return;
    }

    auto& surface = bar.surface;
    if (!surface.texture || !surface.renderTarget || !surface.d2dTarget) {
        return;
    }

    const float transparent[4]{0.0f, 0.0f, 0.0f, 0.0f};
    bar.d3dContext->OMSetRenderTargets(
        1,
        surface.renderTarget.GetAddressOf(),
        nullptr
    );
    const D3D11_VIEWPORT viewport{
        0.0f,
        0.0f,
        static_cast<float>(bar.width),
        static_cast<float>(bar.height),
        0.0f,
        1.0f,
    };
    bar.d3dContext->RSSetViewports(1, &viewport);
    bar.d3dContext->ClearRenderTargetView(
        surface.renderTarget.Get(),
        transparent
    );

    D3D11_MAPPED_SUBRESOURCE mapped{};
    if (SUCCEEDED(bar.d3dContext->Map(
            bar.constants.Get(),
            0,
            D3D11_MAP_WRITE_DISCARD,
            0,
            &mapped
        ))) {
        const auto now = GetTickCount64() / 1000.0;
        *static_cast<Constants*>(mapped.pData) = {
            static_cast<float>(bar.width),
            static_cast<float>(bar.height),
            bar.hover,
            bar.focus,
            bar.press,
            bar.clear,
            static_cast<float>(std::fmod(now, 60.0)),
            0.0f,
        };
        bar.d3dContext->Unmap(bar.constants.Get(), 0);
    }

    bar.d3dContext->IASetInputLayout(nullptr);
    bar.d3dContext->IASetPrimitiveTopology(
        D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST
    );
    bar.d3dContext->VSSetShader(bar.vertexShader.Get(), nullptr, 0);
    bar.d3dContext->PSSetShader(bar.pixelShader.Get(), nullptr, 0);
    ID3D11Buffer* constantBuffer = bar.constants.Get();
    bar.d3dContext->PSSetConstantBuffers(0, 1, &constantBuffer);
    bar.d3dContext->Draw(3, 0);
    bar.d3dContext->Flush();

    DrawDirectWriteOverlay(bar, surface);
    bar.d3dContext->OMSetRenderTargets(0, nullptr, nullptr);
    ComPtr<ID3D11Texture2D> backBuffer;
    const UINT index = bar.swapChain3->GetCurrentBackBufferIndex();
    const HRESULT bufferResult = bar.swapChain->GetBuffer(
        index,
        IID_PPV_ARGS(&backBuffer)
    );
    if (FAILED(bufferResult)) {
        SetError(L"Getting the current composition back buffer", bufferResult);
        return;
    }
    bar.d3dContext->CopyResource(backBuffer.Get(), surface.texture.Get());
    bar.d3dContext->Flush();
    const HRESULT presentResult = bar.swapChain->Present(1, 0);
    if (FAILED(presentResult)) {
        SetError(L"DXGI Present", presentResult);
        return;
    }
    const HRESULT commitResult = bar.compositionDevice->Commit();
    if (FAILED(commitResult)) {
        SetError(L"DirectComposition commit", commitResult);
    }
}

void Notify(SearchBar& bar, UINT event, const wchar_t* text) {
    if (bar.callback != nullptr) {
        bar.callback(static_cast<int>(event), text);
    }
}

void SetAnimating(SearchBar& bar) {
    if (bar.window != nullptr) {
        SetTimer(bar.window, kAnimationTimer, 16, nullptr);
    }
}

bool ApplyRoundedEditRegion(SearchBar& bar) {
    if (bar.edit == nullptr) {
        return false;
    }

    RECT editBounds{};
    if (!GetClientRect(bar.edit, &editBounds)) {
        SetError(
            L"Reading the search edit dimensions",
            HRESULT_FROM_WIN32(GetLastError())
        );
        return false;
    }

    HRGN region = CreateRoundRectRgn(
        0,
        0,
        editBounds.right,
        editBounds.bottom,
        28,
        28
    );
    if (region == nullptr) {
        SetError(
            L"Creating the rounded search edit region",
            HRESULT_FROM_WIN32(GetLastError())
        );
        return false;
    }
    if (!SetWindowRgn(bar.edit, region, TRUE)) {
        const DWORD error = GetLastError();
        DeleteObject(region);
        SetError(
            L"Applying the rounded search edit region",
            HRESULT_FROM_WIN32(error == ERROR_SUCCESS ? ERROR_GEN_FAILURE : error)
        );
        return false;
    }
    return true;
}

void UpdateHover(SearchBar& bar, LPARAM position) {
    const int x = GET_X_LPARAM(position);
    const int y = GET_Y_LPARAM(position);
    const bool inside =
        x >= 0 && y >= 0 && x < bar.width && y < bar.height;
    const bool clear =
        inside && x >= bar.width - 61 && y >= (bar.height - 44) / 2 &&
        y <= (bar.height + 44) / 2;

    bar.hoverTarget = inside ? 1.0f : 0.0f;
    bar.clearTarget = clear;
    SetAnimating(bar);
}

LRESULT CALLBACK EditSubclass(
    HWND edit,
    UINT message,
    WPARAM wParam,
    LPARAM lParam,
    UINT_PTR,
    DWORD_PTR data
) {
    auto* bar = reinterpret_cast<SearchBar*>(data);
    if (bar == nullptr) {
        return DefSubclassProc(edit, message, wParam, lParam);
    }

    if (message == WM_KEYDOWN || message == WM_KEYUP ||
        message == WM_CHAR || message == WM_LBUTTONUP) {
        SetAnimating(*bar);
    }
    if (message == WM_PAINT) {
        PAINTSTRUCT paint{};
        BeginPaint(edit, &paint);
        EndPaint(edit, &paint);
        SetAnimating(*bar);
        return 0;
    }
    if (message == WM_ERASEBKGND) {
        return 1;
    }

    if (message == WM_MOUSEMOVE) {
        TRACKMOUSEEVENT tracking{
            sizeof(TRACKMOUSEEVENT),
            TME_LEAVE,
            edit,
            0,
        };
        if (!bar->trackingEditMouse && TrackMouseEvent(&tracking)) {
            bar->trackingEditMouse = true;
        }
        POINT point{GET_X_LPARAM(lParam), GET_Y_LPARAM(lParam)};
        MapWindowPoints(edit, bar->window, &point, 1);
        SendMessageW(
            bar->window,
            WM_MOUSEMOVE,
            wParam,
            MAKELPARAM(point.x, point.y)
        );
    } else if (message == WM_MOUSELEAVE) {
        bar->trackingEditMouse = false;
        SendMessageW(bar->window, WM_MOUSELEAVE, 0, 0);
    } else if (message == WM_SETFOCUS) {
        bar->focusTarget = 1.0f;
        SetAnimating(*bar);
    } else if (message == WM_KILLFOCUS) {
        bar->focusTarget = 0.0f;
        SetAnimating(*bar);
    } else if (message == WM_KEYDOWN && wParam == VK_RETURN) {
        int length = GetWindowTextLengthW(edit);
        std::wstring text(static_cast<size_t>(length) + 1, L'\0');
        GetWindowTextW(edit, text.data(), length + 1);
        text.resize(static_cast<size_t>(length));
        Notify(*bar, kSubmitEvent, text.c_str());
        return 0;
    } else if (message == WM_KEYDOWN && wParam == VK_ESCAPE) {
        Notify(*bar, kCloseEvent, L"");
        return 0;
    }

    return DefSubclassProc(edit, message, wParam, lParam);
}

LRESULT CALLBACK SearchBarWndProc(
    HWND window,
    UINT message,
    WPARAM wParam,
    LPARAM lParam
) {
    auto* bar = reinterpret_cast<SearchBar*>(
        GetWindowLongPtrW(window, GWLP_USERDATA)
    );
    if (message == WM_NCCREATE) {
        const auto* create = reinterpret_cast<CREATESTRUCTW*>(lParam);
        bar = static_cast<SearchBar*>(create->lpCreateParams);
        bar->window = window;
        SetWindowLongPtrW(
            window,
            GWLP_USERDATA,
            reinterpret_cast<LONG_PTR>(bar)
        );
    }
    if (bar == nullptr) {
        return DefWindowProcW(window, message, wParam, lParam);
    }

    switch (message) {
    case WM_CREATE: {
        bar->edit = CreateWindowExW(
            0,
            L"EDIT",
            L"",
            WS_CHILD | WS_VISIBLE | ES_LEFT | ES_AUTOHSCROLL | WS_TABSTOP,
            64,
            (bar->height - 28) / 2,
            std::max(1, bar->width - 132),
            28,
            window,
            nullptr,
            GetModuleHandleW(nullptr),
            nullptr
        );
        if (bar->edit == nullptr) {
            return -1;
        }
        bar->font = CreateFontW(
            -15,
            0,
            0,
            0,
            FW_NORMAL,
            FALSE,
            FALSE,
            FALSE,
            DEFAULT_CHARSET,
            OUT_DEFAULT_PRECIS,
            CLIP_DEFAULT_PRECIS,
            CLEARTYPE_QUALITY,
            DEFAULT_PITCH | FF_DONTCARE,
            L"Segoe UI"
        );
        if (bar->font != nullptr) {
            SendMessageW(
                bar->edit,
                WM_SETFONT,
                reinterpret_cast<WPARAM>(bar->font),
                TRUE
            );
        }
        if (!SetWindowSubclass(
                bar->edit,
                EditSubclass,
                1,
                reinterpret_cast<DWORD_PTR>(bar)
            )) {
            return -1;
        }
        if (!ApplyRoundedEditRegion(*bar)) {
            return -1;
        }
        return 0;
    }
    case WM_SIZE:
        if (bar->ready) {
            const int width = LOWORD(lParam);
            const int height = HIWORD(lParam);
            if (width > 0 && height > 0) {
                bar->width = width;
                bar->height = height;
                bar->surface = {};
                const HRESULT result = bar->swapChain->ResizeBuffers(
                    2,
                    static_cast<UINT>(width),
                    static_cast<UINT>(height),
                    DXGI_FORMAT_B8G8R8A8_UNORM,
                    0
                );
                if (FAILED(result)) {
                    SetError(L"DXGI ResizeBuffers", result);
                    bar->ready = false;
                    return 0;
                } else {
                    const HRESULT targets = CreateSurfaceTargets(*bar);
                    if (FAILED(targets)) {
                        if (g_lastError.empty()) {
                            SetError(
                                L"Creating resized render targets",
                                targets
                            );
                        }
                        bar->ready = false;
                        return 0;
                    }
                    if (bar->edit != nullptr) {
                        SetWindowPos(
                            bar->edit,
                            nullptr,
                            64,
                            (height - 28) / 2,
                            std::max(1, width - 132),
                            28,
                            SWP_NOZORDER | SWP_NOACTIVATE
                        );
                        if (!ApplyRoundedEditRegion(*bar)) {
                            bar->ready = false;
                            return 0;
                        }
                    }
                    Render(*bar);
                }
            }
        }
        return 0;
    case WM_MOUSEMOVE: {
        TRACKMOUSEEVENT tracking{
            sizeof(TRACKMOUSEEVENT),
            TME_LEAVE,
            window,
            0,
        };
        if (!bar->trackingMouse && TrackMouseEvent(&tracking)) {
            bar->trackingMouse = true;
        }
        UpdateHover(*bar, lParam);
        return 0;
    }
    case WM_MOUSELEAVE:
        bar->trackingMouse = false;
        bar->hoverTarget = 0.0f;
        bar->clearTarget = false;
        SetAnimating(*bar);
        return 0;
    case WM_LBUTTONDOWN:
        bar->pressTarget = true;
        bar->press = 1.0f;
        SetCapture(window);
        SetAnimating(*bar);
        return 0;
    case WM_LBUTTONUP: {
        const bool wasPressed = bar->pressTarget;
        bar->pressTarget = false;
        bar->press = 0.0f;
        if (GetCapture() == window) {
            ReleaseCapture();
        }
        const int x = GET_X_LPARAM(lParam);
        const int y = GET_Y_LPARAM(lParam);
        const bool onClear =
            x >= bar->width - 61 && y >= (bar->height - 44) / 2 &&
            y <= (bar->height + 44) / 2;
        if (wasPressed && onClear) {
            const int length = GetWindowTextLengthW(bar->edit);
            if (length > 0) {
                SetWindowTextW(bar->edit, L"");
                SetFocus(bar->edit);
                Notify(*bar, kClearEvent, L"");
            } else {
                Notify(*bar, kCloseEvent, L"");
            }
        } else if (wasPressed) {
            SetFocus(bar->edit);
        }
        SetAnimating(*bar);
        return 0;
    }
    case WM_COMMAND:
        if (reinterpret_cast<HWND>(lParam) == bar->edit &&
            HIWORD(wParam) == EN_CHANGE) {
            const int length = GetWindowTextLengthW(bar->edit);
            std::wstring text(static_cast<size_t>(length) + 1, L'\0');
            GetWindowTextW(bar->edit, text.data(), length + 1);
            text.resize(static_cast<size_t>(length));
            bar->hasText = !text.empty();
            Notify(*bar, kChangedEvent, text.c_str());
            SetAnimating(*bar);
        }
        return 0;
    case WM_CTLCOLOREDIT: {
        const HDC dc = reinterpret_cast<HDC>(wParam);
        SetTextColor(dc, RGB(245, 248, 255));
        SetBkMode(dc, TRANSPARENT);
        return reinterpret_cast<LRESULT>(GetStockObject(HOLLOW_BRUSH));
    }
    case WM_TIMER:
        if (wParam == kAnimationTimer) {
            const auto ease = [](float current, float target) {
                return current + (target - current) * 0.34f;
            };
            bar->hover = ease(bar->hover, bar->hoverTarget);
            bar->focus = ease(bar->focus, bar->focusTarget);
            bar->press = ease(bar->press, bar->pressTarget ? 1.0f : 0.0f);
            const float clearTarget = bar->clearTarget ? 1.0f : 0.0f;
            bar->clear = ease(bar->clear, clearTarget);
            Render(*bar);
            if (std::abs(bar->hover - bar->hoverTarget) < 0.01f &&
                std::abs(bar->focus - bar->focusTarget) < 0.01f &&
                std::abs(bar->press - (bar->pressTarget ? 1.0f : 0.0f)) < 0.01f &&
                std::abs(bar->clear - clearTarget) < 0.01f) {
                KillTimer(window, kAnimationTimer);
            }
        }
        return 0;
    case WM_PAINT: {
        PAINTSTRUCT paint{};
        BeginPaint(window, &paint);
        Render(*bar);
        EndPaint(window, &paint);
        return 0;
    }
    case WM_NCDESTROY:
        SetWindowLongPtrW(window, GWLP_USERDATA, 0);
        bar->window = nullptr;
        if (bar->font != nullptr) {
            DeleteObject(bar->font);
            bar->font = nullptr;
        }
        return DefWindowProcW(window, message, wParam, lParam);
    default:
        return DefWindowProcW(window, message, wParam, lParam);
    }
}

HRESULT RegisterWindowClass() {
    static bool registered = false;
    if (registered) {
        return S_OK;
    }
    WNDCLASSEXW windowClass{};
    windowClass.cbSize = sizeof(windowClass);
    windowClass.style = CS_HREDRAW | CS_VREDRAW;
    windowClass.lpfnWndProc = SearchBarWndProc;
    windowClass.hInstance = GetModuleHandleW(nullptr);
    windowClass.hCursor = LoadCursorW(nullptr, IDC_IBEAM);
    windowClass.lpszClassName = kWindowClass;
    if (RegisterClassExW(&windowClass) == 0 &&
        GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        return HRESULT_FROM_WIN32(GetLastError());
    }
    registered = true;
    return S_OK;
}

} // namespace

extern "C" __declspec(dllexport) void __cdecl HGS_Destroy();

extern "C" __declspec(dllexport) BOOL __cdecl HGS_Create(
    HWND parent,
    int width,
    int height,
    SearchBarCallback callback
) {
    HGS_Destroy();
    g_lastError.clear();
    if (parent == nullptr || width < 2 || height < 2) {
        g_lastError = L"Invalid parent window or search bar dimensions.";
        return FALSE;
    }

    const HRESULT classResult = RegisterWindowClass();
    if (FAILED(classResult)) {
        SetError(L"RegisterWindowClass", classResult);
        return FALSE;
    }

    auto bar = std::make_unique<SearchBar>();
    bar->width = width;
    bar->height = height;
    bar->callback = callback;
    HWND window = CreateWindowExW(
        0,
        kWindowClass,
        L"",
        WS_CHILD | WS_CLIPSIBLINGS | WS_CLIPCHILDREN,
        0,
        0,
        width,
        height,
        parent,
        nullptr,
        GetModuleHandleW(nullptr),
        bar.get()
    );
    if (window == nullptr) {
        g_lastError = L"Could not create the native search bar window.";
        return FALSE;
    }

    const HRESULT initResult = InitializeRenderer(*bar);
    if (FAILED(initResult)) {
        if (g_lastError.empty()) {
            SetError(L"Initializing the native surface renderer", initResult);
        }
        DestroyWindow(window);
        return FALSE;
    }

    bar->ready = true;
    g_searchBar = bar.release();
    ShowWindow(window, SW_SHOW);
    Render(*g_searchBar);
    return TRUE;
}

extern "C" __declspec(dllexport) void __cdecl HGS_Focus() {
    if (g_searchBar != nullptr && g_searchBar->edit != nullptr) {
        SetFocus(g_searchBar->edit);
    }
}

extern "C" __declspec(dllexport) void __cdecl HGS_Resize(
    int width,
    int height
) {
    if (g_searchBar == nullptr || g_searchBar->window == nullptr) {
        return;
    }
    SetWindowPos(
        g_searchBar->window,
        nullptr,
        0,
        0,
        std::max(width, 2),
        std::max(height, 2),
        SWP_NOZORDER | SWP_NOACTIVATE
    );
}

extern "C" __declspec(dllexport) void __cdecl HGS_Destroy() {
    if (g_searchBar == nullptr) {
        return;
    }
    auto* bar = g_searchBar;
    g_searchBar = nullptr;
    bar->ready = false;
    if (bar->window != nullptr) {
        DestroyWindow(bar->window);
    }
    delete bar;
}

extern "C" __declspec(dllexport) const wchar_t* __cdecl HGS_GetLastError() {
    return g_lastError.c_str();
}
