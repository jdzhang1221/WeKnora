package productdocs

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"testing/fstest"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestHTTPHelpUsesEmbeddedPagesAndLocalAnchors(t *testing.T) {
	lib, err := Load(fstest.MapFS{"03-features/14-wiki.md": {Data: []byte(samplePage)}})
	require.NoError(t, err)
	handler := NewHTTPHandler(lib)
	for _, target := range []string{"/help/", "/help/?q=Wiki", "/help/03-features/14-wiki"} {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest(http.MethodGet, target, nil))
		require.Equal(t, http.StatusOK, w.Code, target)
		assert.Contains(t, w.Header().Get("Content-Type"), "text/html")
		assert.NotContains(t, w.Body.String(), "https://weknora.weixin.qq.com")
		if target == "/help/03-features/14-wiki" {
			assert.Contains(t, w.Body.String(), `id="抽取粒度"`)
			assert.Contains(t, w.Body.String(), `href="/help/03-features/16-observability"`)
		} else {
			assert.Contains(t, w.Body.String(), `/help/03-features/14-wiki`)
		}
	}
}

func TestHTTPHelpRejectsMissingPagesAndUnsafeMarkdown(t *testing.T) {
	lib, err := Load(fstest.MapFS{"03-features/x.md": {Data: []byte("# <script>alert(1)</script>\n\n<script>alert(2)</script>\n\n[bad](javascript:alert(3))\n")}})
	require.NoError(t, err)
	handler := NewHTTPHandler(lib)
	w := httptest.NewRecorder()
	handler.ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/help/03-features/x", nil))
	require.Equal(t, http.StatusOK, w.Code)
	assert.NotContains(t, w.Body.String(), "<script>")
	assert.NotContains(t, w.Body.String(), `href="javascript:`)
	assert.Contains(t, w.Header().Get("Content-Security-Policy"), "default-src 'none'")
	for _, target := range []string{"/help/../../etc/passwd", "/help/missing", "/api/v1/secret"} {
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest(http.MethodGet, target, nil))
		assert.Equal(t, http.StatusNotFound, w.Code, target)
	}
}

func TestHTTPHelpPreservesDeepMCPAndUnicodeHeadingAnchors(t *testing.T) {
	lib, err := Default()
	require.NoError(t, err)
	w := httptest.NewRecorder()
	NewHTTPHandler(lib).ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/help/03-features/08-mcp", nil))
	require.Equal(t, http.StatusOK, w.Code)
	assert.Contains(t, w.Body.String(), `<h5 id="mcp-tool-directory">持久目录的管理</h5>`)
	assert.NotContains(t, w.Body.String(), "{#mcp-tool-directory}")
	assert.Contains(t, w.Body.String(), `<h5 id="授权时序">授权时序</h5>`)

	// Repeated Chinese headings in different sections share one page's slug
	// namespace, exactly as the product index does.
	lib, err = Load(fstest.MapFS{"03-features/deep.md": {Data: []byte("# 帮助\n\n## 一级\n\n##### 重复标题\n\n## 二级\n\n##### 重复标题\n\n###### 显式标题 {#固定-id}\n")}})
	require.NoError(t, err)
	w = httptest.NewRecorder()
	NewHTTPHandler(lib).ServeHTTP(w, httptest.NewRequest(http.MethodGet, "/help/03-features/deep", nil))
	require.Equal(t, http.StatusOK, w.Code)
	assert.Contains(t, w.Body.String(), `<h5 id="重复标题">重复标题</h5>`)
	assert.Contains(t, w.Body.String(), `<h5 id="重复标题-1">重复标题</h5>`)
	assert.Contains(t, w.Body.String(), `<h6 id="固定-id">显式标题</h6>`)
}
