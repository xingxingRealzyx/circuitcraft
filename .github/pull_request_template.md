## What changed and why / 改动和动机

<!-- Link the issue and describe the user-visible effect. / 关联 Issue 并说明用户可观察到的变化。 -->

## Verification / 验证

<!-- Include commands, inputs, expected and actual results. List skipped tests and why.
附命令、输入、预期和实测结果。列出跳过的检查和原因。 -->

- [ ] `cargo fmt --all --check`
- [ ] `cargo clippy --all-targets --locked -- -D warnings`
- [ ] `cargo test --locked`
- [ ] Regression or documented test case added where applicable. / 已补充必要的回归测试或复现实例。
- [ ] Attachments are public and contain no secrets or restricted data. / 附件可公开，已移除凭据及受限数据。

## Compatibility and risks / 兼容性与风险

<!-- Discuss CLI and Rust API behavior, report schema and solver tolerances. Include migration steps and unresolved risks.
说明命令行和 Rust API、报告格式与求解容差的影响，注明迁移步骤和未解决风险。 -->

## UI changes only / 仅限界面改动

<!-- Link FigCraft source and renders reviewed before implementation, then include app verification.
附实现前已复核的 FigCraft 源稿和渲染图链接，并给出实现后的应用验收结果。 -->
