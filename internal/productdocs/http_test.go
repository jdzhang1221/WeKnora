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
