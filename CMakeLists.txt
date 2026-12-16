cmake_minimum_required(VERSION 3.16)
project(edge_ai VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(EDGE_BUILD_TESTS "Build the edge-ai test suite" ON)
option(EDGE_WITH_PADDLE "Build the Paddle Inference C++ backend" OFF)
set(PADDLE_ROOT "" CACHE PATH "Root of the paddle_inference C++ distribution")
set(PADDLE_EXTRA_LIBS "" CACHE STRING "Extra libraries required by paddle_inference")
option(EDGE_WITH_HIK "Build the Hikvision MVS camera backend" OFF)
set(HIK_ROOT "" CACHE PATH "Root of the Hikvision MVS SDK")
set(HIK_EXTRA_LIBS "" CACHE STRING "Extra libraries required by the MVS SDK")
option(EDGE_WITH_PG "Build the PostgreSQL journal backend" OFF)
set(PG_ROOT "" CACHE PATH "Root of the libpq installation")
set(PG_EXTRA_LIBS "" CACHE STRING "Extra libraries required by libpq")
option(EDGE_WITH_MODBUS "Build the Modbus TCP PLC backend" OFF)
set(MODBUS_ROOT "" CACHE PATH "Root of the libmodbus installation")
set(MODBUS_EXTRA_LIBS "" CACHE STRING "Extra libraries required by libmodbus")

file(GLOB_RECURSE EDGE_CORE_SOURCES CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/*.cpp")

if(EDGE_WITH_HIK)
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/HikCameraStub.cpp")
    find_path(HIK_SDK_INCLUDE_DIR MvCameraControl.h
        HINTS "${HIK_ROOT}/include" "${HIK_ROOT}/MVS/include"
              "${HIK_ROOT}/Development/include" "${HIK_ROOT}/MVS/Development/Include")
    find_library(HIK_SDK_LIBRARY NAMES MVCameraControl
        HINTS "${HIK_ROOT}/lib" "${HIK_ROOT}/MVS/lib"
              "${HIK_ROOT}/Development/lib" "${HIK_ROOT}/MVS/Development/Lib")
    if(NOT HIK_SDK_INCLUDE_DIR OR NOT HIK_SDK_LIBRARY)
        message(FATAL_ERROR "Hikvision MVS SDK not found. Set HIK_ROOT to the MVS SDK directory.")
    endif()
else()
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/HikCameraBackend.cpp")
endif()

if(EDGE_WITH_PG)
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/PgJournalStub.cpp")
    find_path(PG_INCLUDE_DIR libpq-fe.h
        HINTS "${PG_ROOT}/include" "/opt/homebrew/include/postgresql@17"
              "/usr/local/include" "/usr/include/postgresql")
    find_library(PG_LIBRARY NAMES pq
        HINTS "${PG_ROOT}/lib" "/opt/homebrew/lib/postgresql@17"
              "/usr/local/lib" "/usr/lib")
    if(NOT PG_INCLUDE_DIR OR NOT PG_LIBRARY)
        message(FATAL_ERROR "libpq not found. Set PG_ROOT to the PostgreSQL client library root.")
    endif()
else()
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/PgJournalBackend.cpp")
endif()

if(EDGE_WITH_MODBUS)
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/ModbusPlcStub.cpp")
    find_path(MODBUS_INCLUDE_DIR modbus.h
        HINTS "${MODBUS_ROOT}/include" "/opt/homebrew/include" "/usr/local/include" "/usr/include")
    find_library(MODBUS_LIBRARY NAMES modbus
        HINTS "${MODBUS_ROOT}/lib" "/opt/homebrew/lib" "/usr/local/lib" "/usr/lib")
    if(NOT MODBUS_INCLUDE_DIR OR NOT MODBUS_LIBRARY)
        message(FATAL_ERROR "libmodbus not found. Set MODBUS_ROOT to the libmodbus installation root.")
    endif()
else()
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/ModbusPlc.cpp")
endif()

if(EDGE_WITH_PADDLE)
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/PaddleBackendStub.cpp")
    find_path(PADDLE_INFERENCE_INCLUDE_DIR paddle_inference_api.h
        HINTS "${PADDLE_ROOT}/include" "${PADDLE_ROOT}/paddle_inference/include")
    find_library(PADDLE_INFERENCE_LIBRARY NAMES paddle_inference
        HINTS "${PADDLE_ROOT}/lib" "${PADDLE_ROOT}/paddle_inference/lib")
    if(NOT PADDLE_INFERENCE_INCLUDE_DIR OR NOT PADDLE_INFERENCE_LIBRARY)
        message(FATAL_ERROR "Paddle Inference not found. Set PADDLE_ROOT to the C++ inference distribution.")
    endif()
else()
    list(REMOVE_ITEM EDGE_CORE_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/src/edge/PaddleInferenceBackend.cpp")
endif()

add_library(edge_core STATIC ${EDGE_CORE_SOURCES})
target_include_directories(edge_core PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
    "${CMAKE_CURRENT_SOURCE_DIR}/include/edge")

if(EDGE_WITH_PG)
    target_include_directories(edge_core PRIVATE "${PG_INCLUDE_DIR}")
    target_link_libraries(edge_core PUBLIC "${PG_LIBRARY}")
    if(PG_EXTRA_LIBS)
        target_link_libraries(edge_core PUBLIC ${PG_EXTRA_LIBS})
    endif()
endif()

if(EDGE_WITH_MODBUS)
    target_include_directories(edge_core PRIVATE "${MODBUS_INCLUDE_DIR}")
    target_link_libraries(edge_core PUBLIC "${MODBUS_LIBRARY}")
    if(MODBUS_EXTRA_LIBS)
        target_link_libraries(edge_core PUBLIC ${MODBUS_EXTRA_LIBS})
    endif()
endif()

if(EDGE_WITH_HIK)
    target_include_directories(edge_core PRIVATE "${HIK_SDK_INCLUDE_DIR}")
    target_link_libraries(edge_core PUBLIC "${HIK_SDK_LIBRARY}")
    if(HIK_EXTRA_LIBS)
        target_link_libraries(edge_core PUBLIC ${HIK_EXTRA_LIBS})
    endif()
endif()

if(EDGE_WITH_PADDLE)
    target_include_directories(edge_core PRIVATE
        "${PADDLE_INFERENCE_INCLUDE_DIR}"
        "${PADDLE_INFERENCE_INCLUDE_DIR}/paddle_inference")
    target_link_libraries(edge_core PUBLIC "${PADDLE_INFERENCE_LIBRARY}")
    if(PADDLE_EXTRA_LIBS)
        target_link_libraries(edge_core PUBLIC ${PADDLE_EXTRA_LIBS})
    endif()
endif()

if(MSVC)
    target_compile_options(edge_core PRIVATE /W4)
else()
    target_compile_options(edge_core PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_executable(edge_inspector "${CMAKE_CURRENT_SOURCE_DIR}/apps/edge_inspector/main.cpp")
target_link_libraries(edge_inspector PRIVATE edge_core)

add_executable(edge_server "${CMAKE_CURRENT_SOURCE_DIR}/apps/edge_server/main.cpp")
target_link_libraries(edge_server PRIVATE edge_core)

if(EDGE_BUILD_TESTS)
    enable_testing()
    add_subdirectory(tests)
endif()
