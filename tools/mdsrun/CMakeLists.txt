# mdsrun (main.cpp) and ref3d (ref3d.cpp): melonDS's core, headless. Build melonDS's core first, without its frontend:
#   cmake -G Ninja -S MELONDS -B MDSBUILD -DBUILD_QT_SDL=OFF -DENABLE_JIT=OFF -DENABLE_OGLRENDERER=OFF -DENABLE_GDBSTUB=OFF -DCMAKE_BUILD_TYPE=Release
#   ninja -C MDSBUILD core
# then: cmake -G Ninja -S tools/mdsrun -B BUILD -DMELONDS=MELONDS -DMELONDS_BUILD=MDSBUILD && ninja -C BUILD
cmake_minimum_required(VERSION 3.16)
project(mdsrun CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if (NOT MELONDS OR NOT MELONDS_BUILD)
    message(FATAL_ERROR "give -DMELONDS=<melonDS source> and -DMELONDS_BUILD=<its build folder>")
endif()
# mdsrun: a game run; ref3d: a 3D job the runtime saved, drawn by melonDS's software renderer
foreach(t mdsrun ref3d)
    add_executable(${t} $<IF:$<STREQUAL:${t},mdsrun>,main.cpp,ref3d.cpp> platform.cpp)
    target_include_directories(${t} PRIVATE ${MELONDS}/src ${MELONDS_BUILD}/src)
    target_link_libraries(${t} PRIVATE ${MELONDS_BUILD}/src/libcore.a ${MELONDS_BUILD}/src/teakra/src/libteakra.a pthread rt)
endforeach()
