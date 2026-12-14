# Extension for Tencent's native/CMakeLists.txt. Keep the verified sources intact.
function(videonote_extend_runner)
    if(APPLE)
        set_property(TARGET wemm-native wemm-native-audio PROPERTY INSTALL_RPATH "@loader_path/../lib")
    endif()

    # FFmpeg 9 removed -vsync. Use its per-stream equivalent on FFmpeg 6+.
    set(compat "${CMAKE_BINARY_DIR}/videonote-include")
    file(COPY "${CMAKE_SOURCE_DIR}/include/" DESTINATION "${compat}")
    file(READ "${compat}/native_video.h" code)
    string(REPLACE [=["-vsync","0"]=] [=["-fps_mode","passthrough"]=] code "${code}")
    file(WRITE "${compat}/native_video.h" "${code}")
    foreach(tool wemm-native wemm-native-audio)
        target_include_directories(${tool} BEFORE PRIVATE "${compat}")
    endforeach()

    # A probe linked into the runner tests exactly the backend that will receive the model.
    set_source_files_properties(src/native_runner.cpp PROPERTIES COMPILE_DEFINITIONS "main=wemm_main")
    target_sources(wemm-native PRIVATE "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/probe.cpp")
endfunction()
cmake_language(DEFER CALL videonote_extend_runner)
