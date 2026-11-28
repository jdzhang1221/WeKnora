package router

import (
	"context"

	"github.com/gin-gonic/gin"

	"github.com/Tencent/WeKnora/internal/logger"
	"github.com/Tencent/WeKnora/internal/productdocs"
)

// RegisterProductDocsRoutes publishes the embedded product manual on the same
// origin as the customer's app. It contains no workspace data or credentials.
func RegisterProductDocsRoutes(r *gin.Engine) {
	library, err := productdocs.Default()
	if err != nil {
		logger.Warnf(context.Background(), "Shunio help pages could not all be loaded: %v", err)
	}
	handler := gin.WrapH(productdocs.NewHTTPHandler(library))
	r.GET("/help/*path", handler)
	r.HEAD("/help/*path", handler)
}
