// A function of two ways, of which one is taken: what tests/cover.py must show so (the other as not covered).
static int two(int n) {
    if (n)
        return 1;
    return 2;
}

int main(int argc, char**) {
    return two(argc) - 1;
}
