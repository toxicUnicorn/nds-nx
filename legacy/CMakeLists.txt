# PC build of one recompiled game, for testing on a computer:
#   cmake -B build -DGAME=games/<name> && cmake --build build && ./build/nds_pc games/<name>
cmake_minimum_required(VERSION 3.16)
project(nds_static_switch C)
set(CMAKE_C_STANDARD 11)
set(GAME "" CACHE PATH "games/<name> with gen/arm9 from tools.recomp")
if(NOT GAME)
  message(FATAL_ERROR "pass -DGAME=games/<name>")
endif()
file(GLOB RUNTIME_SRC runtime/src/*.c)
file(GLOB GAME_SRC ${GAME}/gen/arm9/*.c)
add_executable(nds_pc port/pc/main_pc.c ${RUNTIME_SRC} ${GAME_SRC})
target_include_directories(nds_pc PRIVATE runtime/include)
target_compile_options(nds_pc PRIVATE -fno-strict-aliasing -ffp-contract=off -Wno-unused-label -Wno-unused-variable)
