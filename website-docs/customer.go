package websitedocs

import (
	"bytes"
	"errors"
	"io/fs"
	"regexp"
	"strings"
)

type brandedPages struct{}

func (brandedPages) Open(name string) (fs.File, error) {
	f, err := publishedPages.Open(name)
	if err != nil || !strings.HasSuffix(name, ".md") {
		return f, err
	}
	info, err := f.Stat()
	f.Close()
	if err != nil {
		return nil, err
	}
	raw, err := customerPages.ReadFile("customer/" + name)
	if errors.Is(err, fs.ErrNotExist) {
		raw, err = publishedPages.ReadFile(name)
	}
	if err != nil {
		return nil, err
	}
	body := []byte(customerMarkdown(string(raw)))
	return &brandedFile{Reader: bytes.NewReader(body), info: brandedInfo{FileInfo: info, size: int64(len(body))}}, nil
}

type brandedFile struct {
	*bytes.Reader
	info fs.FileInfo
}

func (f *brandedFile) Stat() (fs.FileInfo, error) { return f.info, nil }
func (f *brandedFile) Close() error               { return nil }

type brandedInfo struct {
	fs.FileInfo
	size int64
}

func (i brandedInfo) Size() int64 { return i.size }

var customerInlineCode = regexp.MustCompile("`[^`]*`")

// Keep commands, package paths and third-party identities intact. Only prose is
// branded; installation differences live in explicit customer overrides.
func customerMarkdown(markdown string) string {
	markdown = strings.ReplaceAll(markdown, "https://weknora.weixin.qq.com/docs/", "/help/")
	lines := strings.Split(markdown, "\n")
	fence := ""
	for i, line := range lines {
		trim := strings.TrimSpace(line)
		if strings.HasPrefix(trim, "```") || strings.HasPrefix(trim, "~~~") {
			marker := trim[:3]
			if fence == "" {
				fence = marker
			} else if marker == fence {
				fence = ""
			}
			continue
		}
		if fence != "" {
			continue
		}
		var out strings.Builder
		last := 0
		for _, span := range customerInlineCode.FindAllStringIndex(line, -1) {
			out.WriteString(customerProse(line[last:span[0]]))
			out.WriteString(line[span[0]:span[1]])
			last = span[1]
		}
		out.WriteString(customerProse(line[last:]))
		lines[i] = out.String()
	}
	return strings.Join(lines, "\n")
}

func customerProse(s string) string {
	// These are real external services and source/distribution references.
	protected := []string{"WeKnora Cloud", "WeKnoraCloud", "github.com/Tencent/WeKnora", "github.com/tencent/WeKnora"}
	for i, value := range protected {
		s = strings.ReplaceAll(s, value, "\x00"+string(rune('A'+i))+"\x00")
	}
	s = strings.ReplaceAll(s, "WeKnora（维娜拉）是腾讯开源的知识库问答系统", "Shunio 数牛是面向客户交付的智能知识平台")
	s = strings.ReplaceAll(s, "WeKnora", "Shunio")
	for i, value := range protected {
		s = strings.ReplaceAll(s, "\x00"+string(rune('A'+i))+"\x00", value)
	}
	return s
}
