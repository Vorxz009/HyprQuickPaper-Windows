cmake_minimum_required(VERSION 3.21)

project(HyprQuickPaperNativeSearch LANGUAGES CXX)

if(NOT WIN32)
    message(FATAL_ERROR "The native search bar can only be built on Windows.")
endif()

set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

add_library(HyprQuickPaperNativeSearch SHARED
    src/search.cpp
)

target_compile_features(HyprQuickPaperNativeSearch PRIVATE cxx_std_20)
target_compile_definitions(HyprQuickPaperNativeSearch PRIVATE
    UNICODE
    _UNICODE
    WIN32_LEAN_AND_MEAN
    NOMINMAX
)
target_compile_options(HyprQuickPaperNativeSearch PRIVATE
    /W4
    /permissive-
    /EHsc
)
target_link_libraries(HyprQuickPaperNativeSearch PRIVATE
    d3d11
    dxgi
    dcomp
    d2d1
    dwrite
    d3dcompiler
    dwmapi
    comctl32
    ole32
)

set_property(TARGET HyprQuickPaperNativeSearch APPEND PROPERTY LINK_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/shaders/surface.hlsl"
)

add_custom_command(TARGET HyprQuickPaperNativeSearch POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_directory
        "${CMAKE_CURRENT_SOURCE_DIR}/shaders"
        "$<TARGET_FILE_DIR:HyprQuickPaperNativeSearch>/shaders"
)
