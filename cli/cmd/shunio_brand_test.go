package cmd

import (
	"bytes"
	"testing"

	"github.com/Tencent/WeKnora/cli/internal/build"
	"github.com/Tencent/WeKnora/cli/internal/cmdutil"
	"github.com/stretchr/testify/require"
)

func TestCustomerCommandHelpAndVersionKeepJSONContract(t *testing.T) {
	oldCommand, oldProduct := build.CommandName, build.ProductName
	build.CommandName, build.ProductName = "shunio", "Shunio"
	t.Cleanup(func() { build.CommandName, build.ProductName = oldCommand, oldProduct })
	for _, args := range [][]string{{"--help"}, {"version", "--format", "text"}, {"version", "--format", "json"}} {
		var out bytes.Buffer
		cmd := NewRootCmd(cmdutil.New())
		cmd.SetOut(&out)
		cmd.SetArgs(args)
		require.NoError(t, cmd.Execute())
		if args[len(args)-1] == "json" {
			require.Contains(t, out.String(), `"ok":true`)
			require.Contains(t, out.String(), `"version":`)
		} else {
			require.Contains(t, out.String(), "shunio")
			require.NotContains(t, out.String(), "weknora ")
		}
	}
}
