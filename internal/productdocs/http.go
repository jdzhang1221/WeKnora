package productdocs

import (
	"bytes"
	"html/template"
	"net/http"
	"strings"

	"github.com/yuin/goldmark"
	"github.com/yuin/goldmark/extension"
	"github.com/yuin/goldmark/parser"
	"github.com/yuin/goldmark/util"
)

// HTTPHandler serves the same embedded, versioned documentation used by the
// assistant. It needs no external documentation site or client-side JavaScript.
type HTTPHandler struct {
	library *Library
}

func NewHTTPHandler(library *Library) *HTTPHandler { return &HTTPHandler{library: library} }

type helpSection struct {
	Anchor  string
	Heading string
	Body    template.HTML
}

type helpView struct {
	Title    string
	Query    string
	Docs     []*Doc
	Hits     []Hit
	Sections []helpSection
}

var helpMarkdown = goldmark.New(goldmark.WithExtensions(extension.GFM),
	goldmark.WithParserOptions(parser.WithHeadingAttribute(),
		parser.WithASTTransformers(util.Prioritized(helpHeadingTransformer{}, 100))))

var helpTemplate = template.Must(template.New("help").Parse(`<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{.Title}} · Shunio 数牛帮助</title><link rel="icon" href="/brand/shunio-icon.png" type="image/png"><style>
body{margin:0;background:#f7faf9;color:#20322d;font:16px/1.75 system-ui,sans-serif}main{max-width:980px;margin:auto;padding:32px 24px 80px}a{color:#087c5c}header{border-bottom:1px solid #dbe8e2;padding-bottom:20px}input,button{font:inherit;padding:8px 12px;border:1px solid #b8cec4;border-radius:6px}input{max-width:65%}h1,h2,h3,h4{line-height:1.4;scroll-margin-top:24px}section{margin-top:28px}pre{padding:16px;background:#eaf1ee;overflow:auto;border-radius:8px}code{font-family:ui-monospace,monospace;overflow-wrap:anywhere}table{border-collapse:collapse;display:block;overflow:auto}th,td{border:1px solid #cbded4;padding:8px}blockquote{border-left:3px solid #99bfae;padding-left:16px;color:#4d665a}nav ul{columns:2;column-width:280px}li{break-inside:avoid}footer{margin-top:48px;color:#60766b}article img{max-width:100%}
</style></head><body><main><header><a href="/help/">Shunio 数牛 · 帮助中心</a>
<form action="/help/" method="get"><input type="search" name="q" value="{{.Query}}" placeholder="搜索功能、配置与使用方法" aria-label="搜索帮助"><button type="submit">搜索</button></form></header>
<h1>{{.Title}}</h1>{{if .Query}}<ul>{{range .Hits}}<li><a href="{{.Section.URL}}">{{.Section.Trail}}</a><p>{{.Snippet}}</p></li>{{else}}<li>没有匹配的内容，请尝试其他关键词。</li>{{end}}</ul>{{end}}
{{if .Docs}}<nav><ul>{{range .Docs}}<li><a href="{{.URL}}">{{.Category}} · {{.Title}}</a></li>{{end}}</ul></nav>{{end}}
<article>{{range .Sections}}<section{{if .Anchor}} id="{{.Anchor}}"{{end}}>{{if .Anchor}}<h2>{{.Heading}}</h2>{{end}}{{.Body}}</section>{{end}}</article>
<footer>帮助内容随当前 Shunio 版本一起交付。</footer></main></body></html>`))

func (h *HTTPHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		w.Header().Set("Allow", "GET, HEAD")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if h.library == nil {
		http.Error(w, "Shunio help is unavailable", http.StatusServiceUnavailable)
		return
	}
	if !strings.HasPrefix(r.URL.Path, PublicBaseURL) {
		http.NotFound(w, r)
		return
	}
	view := helpView{Title: "使用帮助"}
	page := strings.TrimPrefix(r.URL.Path, PublicBaseURL)
	if page == "" {
		view.Query = strings.TrimSpace(r.URL.Query().Get("q"))
		if view.Query == "" {
			view.Docs = h.library.Docs("")
		} else {
			view.Title = "搜索结果"
			view.Hits = h.library.Search(view.Query, "", 30)
		}
	} else {
		doc, _, ok := h.library.Doc(page)
		if !ok {
			http.NotFound(w, r)
			return
		}
		view.Title = doc.Title
		ids := &helpHeadingIDs{seen: map[string]bool{}}
		ids.Put([]byte(slugify(doc.Title)))
		for _, section := range doc.Sections {
			if section.Anchor != "" {
				ids.Put([]byte(section.Anchor))
			}
			var body bytes.Buffer
			if err := helpMarkdown.Convert([]byte(section.Content), &body,
				parser.WithContext(parser.NewContext(parser.WithIDs(ids)))); err != nil {
				http.Error(w, "Shunio help could not be rendered", http.StatusInternalServerError)
				return
			}
			// Goldmark's default renderer rejects raw HTML and unsafe link
			// protocols. Do not enable html.WithUnsafe here.
			view.Sections = append(view.Sections, helpSection{
				Anchor: section.Anchor, Heading: section.Heading, Body: template.HTML(body.String()),
			})
		}
	}
	var output bytes.Buffer
	if err := helpTemplate.Execute(&output, view); err != nil {
		http.Error(w, "Shunio help could not be rendered", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'self'")
	w.Header().Set("Cache-Control", "no-cache")
	if r.Method != http.MethodHead {
		_, _ = w.Write(output.Bytes())
	}
}
