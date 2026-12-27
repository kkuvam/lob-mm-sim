cmake_minimum_required(VERSION 3.16)
project(lobmm_cpp CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Default to Release if the user did not pick a build type.
if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

# Spec: Release == -O3 -march=native
set(CMAKE_CXX_FLAGS_RELEASE "-O3 -march=native -DNDEBUG")

add_library(lobmm_core
  src/order_book.cpp
  src/exchange_sim.cpp
  src/symmetric_quoter.cpp
  src/avellaneda_stoikov.cpp
  src/toxicity_aware_as.cpp
  src/metrics.cpp
  src/replay.cpp
  src/config.cpp)
target_include_directories(lobmm_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_compile_options(lobmm_core PRIVATE -Wall -Wextra)

add_executable(lobmm_sim src/main.cpp)
target_link_libraries(lobmm_sim PRIVATE lobmm_core)

enable_testing()
add_executable(lobmm_tests tests/test_main.cpp)
target_link_libraries(lobmm_tests PRIVATE lobmm_core)
add_test(NAME unit_tests COMMAND lobmm_tests)
