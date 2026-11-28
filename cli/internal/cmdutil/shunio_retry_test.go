package cmdutil

import (
	"bytes"
	"testing"

	"github.com/Tencent/WeKnora/cli/internal/build"
	"github.com/stretchr/testify/require"
)

func TestCustomerRetryUsesShippedCommandWithoutMutatingError(t *testing.T) {
	old := build.CommandName
	build.CommandName = "shunio"
	t.Cleanup(func() { build.CommandName = old })
	err := NewError(CodeAuthUnauthenticated, "login required").
		WithHint("run weknora auth login").WithRetryArgv([]string{"weknora", "auth", "login"})
	detail := ErrorToDetail(err)
	require.Equal(t, []string{"shunio", "auth", "login"}, detail.RetryArgv)
	require.Equal(t, "run shunio auth login", detail.Hint)
	require.Equal(t, []string{"weknora", "auth", "login"}, err.RetryArgv)
	other := NewError(CodeAuthUnauthenticated, "login required").WithRetryArgv([]string{"other", "login"})
	require.Equal(t, []string{"other", "login"}, ErrorToDetail(other).RetryArgv)
	oldMode := globalFormatMode
	globalFormatMode = "text"
	t.Cleanup(func() { globalFormatMode = oldMode })
	var prose bytes.Buffer
	PrintError(&prose, err)
	require.Contains(t, prose.String(), "retry: shunio auth login")
	require.NotContains(t, prose.String(), "weknora auth")
}
