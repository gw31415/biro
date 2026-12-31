mod metadata;
use metadata::cancel;

mod version {
    include!("upstream/build.rs");

    pub fn generate() {
        main();
    }
}

fn main() {
    version::generate();
    metadata::main();
}
