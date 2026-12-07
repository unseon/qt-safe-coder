#include <memory>
#include <utility>
int main() {
    auto a = std::make_unique<int>(42);
    int* p = a.get();
    auto b = std::move(a);
    a.reset();
    b.reset();
    return *p;
}
