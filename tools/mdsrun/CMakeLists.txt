# mdsrun: melonDS's core, headless (main.cpp). Build melonDS's core first, without its frontend:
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
add_executable(mdsrun main.cpp)
target_include_directories(mdsrun PRIVATE ${MELONDS}/src ${MELONDS_BUILD}/src)
target_link_libraries(mdsrun PRIVATE ${MELONDS_BUILD}/src/libcore.a ${MELONDS_BUILD}/src/teakra/src/libteakra.a pthread rt)
