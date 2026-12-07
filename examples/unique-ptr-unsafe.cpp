#include <memory>

int main()
{
    auto owner = std::make_unique<int>(42);
    int* borrowed = owner.get();
    owner.reset();
    int value = *borrowed; // Intentional UAF fixture. Analyze without running.
    return value;
}
