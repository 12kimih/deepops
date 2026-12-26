// Renders an account template of roles/warewulf (tasks/overlays.yml) as Warewulf does:
// account_template TEMPLATE SERVER_FILE IMAGE_FILE. Its functions are the ones the template
// uses, as sprig and Warewulf define them (internal/pkg/overlay, templateFunc: Include,
// IncludeFrom, UniqueField).
package main

import (
	"fmt"
	"os"
	"reflect"
	"slices"
	"strings"
	"text/template"
)

func items(list any) []string {
	out := []string{}
	for v, i := reflect.ValueOf(list), 0; i < v.Len(); i++ {
		out = append(out, fmt.Sprint(v.Index(i).Interface()))
	}
	return out
}

func read(path string) string {
	text, err := os.ReadFile(path)
	if err != nil {
		panic(err)
	}
	return string(text)
}

func main() {
	functions := template.FuncMap{
		"Include":     func(string) string { return read(os.Args[2]) },
		"IncludeFrom": func(string, string) string { return read(os.Args[3]) },
		"UniqueField": func(sep string, index int, text string) string {
			seen, out := map[string]bool{}, []string{}
			for _, line := range strings.Split(text, "\n") {
				field := ""
				if fields := strings.Split(line, sep); index < len(fields) {
					field = fields[index]
				}
				if field == "" || !seen[field] {
					out = append(out, line)
				}
				seen[field] = true
			}
			return strings.Join(out, "\n")
		},
		"append":    func(list any, one any) []string { return append(items(list), fmt.Sprint(one)) },
		"compact":   func(list any) []string { return slices.DeleteFunc(items(list), func(s string) bool { return s == "" }) },
		"concat":    func(a any, b any) []string { return append(items(a), items(b)...) },
		"has":       func(one string, list any) bool { return slices.Contains(items(list), one) },
		"hasPrefix": func(prefix, text string) bool { return strings.HasPrefix(text, prefix) },
		"initial":   func(list any) []string { all := items(list); return all[:len(all)-1] },
		"join":      func(sep string, list any) string { return strings.Join(items(list), sep) },
		"last":      func(list any) string { all := items(list); return all[len(all)-1] },
		"list":      func() []string { return []string{} },
		"splitList": func(sep, text string) []string { return strings.Split(text, sep) },
		"trim":      strings.TrimSpace,
		"uniq": func(list any) []string {
			out := []string{}
			for _, one := range items(list) {
				if !slices.Contains(out, one) {
					out = append(out, one)
				}
			}
			return out
		},
	}
	data := map[string]any{"Paths": map[string]string{"Sysconfdir": "/etc"}, "ImageName": "image"}
	page := template.Must(template.New("page").Funcs(functions).Parse(read(os.Args[1])))
	if err := page.Execute(os.Stdout, data); err != nil {
		panic(err)
	}
}
