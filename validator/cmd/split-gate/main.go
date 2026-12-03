package main

import (
	"os"

	"github.com/redhat-et/protobot/validator/internal/splitgatecli"
)

func main() {
	os.Exit(splitgatecli.Run(os.Args[1:], os.Stdout, os.Stderr))
}
