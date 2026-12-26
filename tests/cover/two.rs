// A function of two ways, of which one is taken: what tests/cover.py must show so (the other as not covered).
fn two(n: usize) -> i32 {
    if n > 0 {
        return 1;
    }
    2
}

fn main() {
    std::process::exit(two(std::env::args().count()) - 1);
}
