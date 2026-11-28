package websitedocs

import (
	"io/fs"
	"strings"
	"testing"
)

func TestCustomerPagesPreserveCommandsAndVendorIdentity(t *testing.T) {
	in := "# WeKnora\nWeKnora 使用 WeKnora Cloud。`github.com/Tencent/WeKnora/client`\n```sh\n./WeKnora\n```\n[帮助](https://weknora.weixin.qq.com/docs/03-features/14-wiki)"
	out := customerMarkdown(in)
	for _, want := range []string{"# Shunio", "Shunio 使用 WeKnora Cloud", "`github.com/Tencent/WeKnora/client`", "./WeKnora", "](/help/03-features/14-wiki)"} {
		if !strings.Contains(out, want) {
			t.Fatalf("missing %q in %s", want, out)
		}
	}
}

func TestCustomerPagesExposeInstallOverrideAndDirectories(t *testing.T) {
	data, err := fs.ReadFile(Pages, "01-getting-started/02-installation.md")
	if err != nil || !strings.Contains(string(data), "compose.customer.yml") {
		t.Fatalf("customer installation page missing: %v", err)
	}
	entries, err := fs.ReadDir(Pages, ".")
	if err != nil || len(entries) == 0 {
		t.Fatalf("document discovery failed: %v", err)
	}
	if _, err := fs.ReadFile(Pages, "../LICENSE"); err == nil {
		t.Fatal("invalid document path accepted")
	}
}
