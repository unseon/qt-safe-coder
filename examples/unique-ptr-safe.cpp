#include <memory>

int main()
{
    auto owner = std::make_unique<int>(42);
    int* borrowed = owner.get();
    int value = *borrowed;
    owner.reset();
    return value;
}
