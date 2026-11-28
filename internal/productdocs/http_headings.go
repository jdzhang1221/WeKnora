package productdocs

import (
	"github.com/yuin/goldmark/ast"
	"github.com/yuin/goldmark/parser"
	"github.com/yuin/goldmark/text"
)

// Share the product index's Unicode slug and de-duplication rules across every
// rendered section of one page, including headings deeper than the index.
type helpHeadingIDs struct{ seen map[string]bool }

func (ids *helpHeadingIDs) Generate(value []byte, _ ast.NodeKind) []byte {
	return []byte(uniqueSlug(ids.seen, "", plainText(string(value))))
}

func (ids *helpHeadingIDs) Put(value []byte) { ids.seen[string(value)] = true }

type helpHeadingTransformer struct{}

func (helpHeadingTransformer) Transform(doc *ast.Document, reader text.Reader, context parser.Context) {
	ids := context.IDs().(*helpHeadingIDs)
	_ = ast.Walk(doc, func(node ast.Node, entering bool) (ast.WalkStatus, error) {
		heading, ok := node.(*ast.Heading)
		if !entering || !ok {
			return ast.WalkContinue, nil
		}
		custom := ""
		if value, ok := heading.AttributeString("id"); ok {
			if raw, ok := value.([]byte); ok {
				custom = string(raw)
			}
		}
		label := plainText(string(heading.Lines().Value(reader.Source())))
		anchor := uniqueSlug(ids.seen, custom, label)
		// Only the documented {#id} is retained; do not expose arbitrary
		// Markdown heading attributes through the help renderer.
		heading.RemoveAttributes()
		heading.SetAttributeString("id", []byte(anchor))
		return ast.WalkContinue, nil
	})
}
