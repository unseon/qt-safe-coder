#include <memory>
int main() {
    int* borrowed = nullptr;
    for (int i = 0; i < 2; ++i) {
        auto owner = std::make_unique<int>(12);
        borrowed = owner.get();
        int value = *borrowed;
    }
    return *borrowed;
}
