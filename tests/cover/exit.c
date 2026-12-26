/* Linked into every measured program (tests/cover.py): _Exit leaves without gcov's data being written; here it is
   written first. A program that crashes still leaves none, and its check fails. */
void __gcov_dump(void);
void __real__Exit(int) __attribute__((noreturn));
void __wrap__Exit(int code) { __gcov_dump(); __real__Exit(code); }
