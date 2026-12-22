// The window's markup (ui/app.slint) into Rust, when there is a window.
fn main() {
    #[cfg(feature = "gui")]
    {
        let cfg = slint_build::CompilerConfiguration::new().with_style("fluent-dark".into())
            .embed_resources(slint_build::EmbedResourcesKind::EmbedFiles); // (the fonts inside the program)
        slint_build::compile_with_config("ui/app.slint", cfg).expect("ui/app.slint");
    }
}
